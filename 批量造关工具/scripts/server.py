"""Loopback HTTP entry point and fair, checkpointed process scheduling."""
from __future__ import annotations

import argparse
import assessment
import experiment
import level_table
import lab
import concurrent.futures
from concurrent.futures.process import BrokenProcessPool
import errno
import json
import logging
import mimetypes
import multiprocessing
import os
from pathlib import Path
import signal
import shutil
import socket
import subprocess
import sqlite3
import sys
import threading
import time
import traceback
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit
from launcher import open_tool_page

from batch_store import API_VERSION, MAX_WORKERS, ROOT, PartialCropExport, Store, dump, produce
from repository_paths import completed_folders, confirmed_folder

def pick_directory(body):
    labels = {'csv':'选择 CSV 配置目录','repo':'选择模板仓库目录','tileRepo':'选择 Tile 仓模板目录','output':'选择模板输出目录','history':'选择历史模板目录'}
    kind = body.get('kind')
    if kind not in labels:
        raise ValueError('未知的目录用途。')
    current = body.get('current') or str(Path.home())
    if not isinstance(current,str):
        raise ValueError('目录格式无效。')
    initial = Path(current).expanduser()
    if not initial.is_absolute() or not initial.is_dir():
        initial = Path.home()
    if sys.platform == 'darwin':
        command = ['/usr/bin/osascript','-e',"""on run argv
            try
                activate
                set initialFolder to POSIX file (item 2 of argv) as alias
                if (item 3 of argv) is "history" then
                    set folders to choose folder with prompt (item 1 of argv) default location initialFolder with multiple selections allowed
                    set paths to {}
                    repeat with f in folders
                        set end of paths to POSIX path of f
                    end repeat
                    set AppleScript's text item delimiters to linefeed
                    return paths as text
                end if
                return POSIX path of (choose folder with prompt (item 1 of argv) default location initialFolder)
            on error number -128
                return ""
            end try
        end run""",labels[kind],str(initial),kind]
    else:
        script = """import sys,tkinter as tk
from tkinter import filedialog
root=tk.Tk()
root.withdraw()
print(filedialog.askdirectory(title=sys.argv[1],initialdir=sys.argv[2]) or '')
root.destroy()
"""
        command = [sys.executable,'-c',script,labels[kind],str(initial)]
    try:
        result = subprocess.run(command,capture_output=True,text=True,timeout=300,check=True)
    except (OSError,subprocess.SubprocessError) as exc:
        raise ValueError('系统目录选择器未能打开，可以直接输入目录的完整路径。') from exc
    selected = result.stdout.rstrip('\n')
    if kind=='history':
        paths = [str(Path(path).resolve()) for path in selected.splitlines() if path]
        return {'paths':paths,'path':paths[0] if paths else ''}
    return {'path':str(Path(selected).resolve()) if selected else ''}

_cancel_flags = None

def init_worker(flags):
    global _cancel_flags
    _cancel_flags = flags

def compute_unit(index, args):
    def checkpoint():
        if _cancel_flags[index]:
            raise concurrent.futures.CancelledError()
    checkpoint()
    result = produce(*args,checkpoint=checkpoint)
    checkpoint()
    return result

class Scheduler:
    def __init__(self, store):
        self.store = store
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.thread = threading.Thread(target=self.run, name='candidate-dispatch')
        self.thread.start()

    def run(self):
        pool = None
        futures = {}
        context = multiprocessing.get_context('spawn')
        flags = context.RawArray('b',MAX_WORKERS)
        available = set(range(MAX_WORKERS))
        try:
            while not self.stop.is_set():
                self.wake.clear()
                try:
                    self.store.flush_download_receipt()
                    for future in list(futures):
                        if future.done():
                            slot,args,owner,index = futures[future]
                            result,error = None,None
                            try:
                                result = future.result()
                            except concurrent.futures.CancelledError:
                                self.store.interrupted(slot)
                                self.store.detach_unit(slot)
                                available.add(index)
                                del futures[future]
                                continue
                            except BrokenProcessPool:
                                error = '工作进程意外退出，将在预算内重试。'
                                if pool is owner:
                                    pool.shutdown(wait=False,cancel_futures=True)
                                    pool = None
                            except Exception as exc:
                                error = str(exc) or type(exc).__name__
                            self.store.finish(slot,args,result,error)
                            self.store.detach_unit(slot)
                            available.add(index)
                            del futures[future]

                    while len(futures) < MAX_WORKERS and not self.stop.is_set():
                        reserved = self.store.reserve()
                        if not reserved:
                            break
                        slot,args = reserved
                        index = available.pop()
                        self.store.attach_unit(slot,flags,index)
                        try:
                            if pool is None:
                                pool = concurrent.futures.ProcessPoolExecutor(
                                    max_workers=MAX_WORKERS, mp_context=context,initializer=init_worker,initargs=(flags,))
                            future = pool.submit(compute_unit,index,args)
                        except (OSError, RuntimeError) as exc:
                            # Route submit failures through the same retryable DB
                            # checkpoint as worker failures before releasing the slot.
                            failed = concurrent.futures.Future()
                            failed.set_exception(exc)
                            futures[failed] = (slot,args,pool,index)
                            if pool:
                                pool.shutdown(wait=False,cancel_futures=True)
                                pool = None
                            break
                        futures[future] = (slot,args,pool,index)
                        future.add_done_callback(lambda _: self.wake.set())
                    self.store.scheduler_error = ''
                except sqlite3.Error as exc:
                    # Preserve completed futures until the transaction commits. For
                    # example, freeing disk space will let work resume on the next tick.
                    self.store.scheduler_error = f'本地记录暂时无法写入：{exc}'
                self.wake.wait(.5)
        finally:
            for _,_,_,index in futures.values():
                flags[index] = 1
            if pool:
                pool.shutdown(wait=True,cancel_futures=True)
            # Finish calculations that have completed before closing the database.
            for future,(slot,args,_,_) in futures.items():
                self.store.detach_unit(slot)
                try:
                    result = future.result()
                except concurrent.futures.CancelledError:
                    self.store.interrupted(slot)
                except Exception as exc:
                    self.store.finish(slot,args,None,str(exc) or type(exc).__name__)
                else:
                    self.store.finish(slot,args,result,None)

    def close(self):
        self.stop.set()
        self.wake.set()
        self.thread.join()

class LocalServer(ThreadingHTTPServer):
    # Reloads open scripts and styles in parallel before the accept loop catches up.
    request_queue_size = socket.SOMAXCONN
    daemon_threads = False
    allow_reuse_address = True
    desktop = False
    grace = 10

    def __init__(self,*args):
        super().__init__(*args)
        self.pages = 0
        self.page_lock = threading.Lock()
        self.idle_since = None
        self.closing = threading.Event()

    def watch_page(self, handler):
        with self.page_lock:
            if self.closing.is_set():
                return
            self.pages += 1
            self.idle_since = None
        try:
            handler.send_response(200)
            handler.send_header('Content-Type','application/octet-stream')
            handler.send_header('Cache-Control','no-store')
            handler.end_headers()
            while not self.closing.is_set():
                handler.wfile.write(b'.')
                if self.closing.wait(1):
                    break
        finally:
            with self.page_lock:
                self.pages -= 1
                if not self.pages:
                    self.idle_since = time.monotonic()

    def service_actions(self):
        if self.idle_since is None or time.monotonic()-self.idle_since < self.grace:
            return
        # Simulations cannot resume a paused search after process exit.
        with self.lab.lock:
            if self.lab.jobs:
                return
        with self.store.lock:
            if self.store.db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone():
                return
        with self.page_lock:
            if self.idle_since is not None and time.monotonic()-self.idle_since >= self.grace and not self.closing.is_set():
                self.closing.set()
                threading.Thread(target=self.shutdown,daemon=True).start()

    def server_close(self):
        self.closing.set()
        super().server_close()

class Handler(BaseHTTPRequestHandler):
    server_version = 'TileBatch/1'

    def setup(self):
        super().setup()
        self.connection.settimeout(45)

    def log_message(self, fmt, *args):
        if getattr(self.server,'verbose',False):
            super().log_message(fmt,*args)

    def reply(self, body, status=200, mime='application/json; charset=utf-8', etag=None):
        data = body if isinstance(body,bytes) else dump(body).encode()
        self.send_response(status)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-cache' if etag else 'no-store')
        if etag:
            self.send_header('ETag',etag)
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def guard(self):
        port = self.server.server_port
        authority = self.headers.get('Host','').lower()
        if authority not in (f'127.0.0.1:{port}',f'localhost:{port}'):
            raise PermissionError('仅允许通过启动器给出的本机地址访问。')
        origin = self.headers.get('Origin')
        if (origin and origin != 'http://'+authority) or self.headers.get('Sec-Fetch-Site') == 'cross-site':
            raise PermissionError('仅接受本机工具页面发起的请求。')

    def body(self):
        if self.headers.get_content_type() != 'application/json':
            raise ValueError('请求需要 JSON 格式。')
        size = int(self.headers.get('Content-Length','0'))
        if not 0 < size <= 32*1024*1024:
            raise ValueError('请求超过 32 MiB 或为空。请分批导入。')
        body = json.loads(self.rfile.read(size))
        if not isinstance(body,dict):
            raise ValueError('请求需要 JSON 对象。')
        return body

    def serve(self):
        self.guard()
        target = urlsplit(self.path)
        path = unquote(target.path)
        store = self.server.store
        if self.command in ('GET','HEAD'):
            if path == '/api/instance':
                # Give a relaunch during the exit countdown time to reconnect its tab.
                with self.server.page_lock:
                    if self.headers.get('X-Batch-Launch') == store.instance and self.server.idle_since is not None:
                        self.server.idle_since = time.monotonic()
                    pages = self.server.pages
                return self.reply({'apiVersion':API_VERSION,'instance':store.instance,'pages':pages,'desktop':self.server.desktop})
            if path == '/api/job-receipt':
                ident = parse_qs(target.query).get('id',[''])[0]
                return self.reply(store.lookup_job_receipt(ident))
            if path == '/api/state':
                since = parse_qs(target.query).get('since',[None])[0]
                active = self.server.lab.active_count()
                with store.lock:
                    recent = parse_qs(target.query).get('session') == ['1']
                    tag = f'"{store.instance}-{store.revision}-{active}-{int(recent)}"'
                    if self.headers.get('If-None-Match') == tag:
                        result,status = b'',304
                    else:
                        result,status = store.state(since,session=recent),200
                        result['activeSimulations'] = active
                        if self.server.desktop and not result.get('unchanged'):
                            result['hasPending'] = store.pending_outputs()
                return self.reply(result,status,etag=tag)
            if path == '/api/logs':
                query = parse_qs(target.query)
                job = query.get('id',[''])[0]
                before = int(query['before'][0]) if 'before' in query else None
                return self.reply({'logs':store.logs(job,before,int(query.get('limit',['50'])[0]))})
            if path == '/api/board':
                ident = parse_qs(target.query).get('id',[''])[0]
                return self.reply(store.board(ident))
            front = (ROOT / 'frontend').resolve()
            asset = (front / (path.lstrip('/') or 'index.html')).resolve()
            if front not in asset.parents or not asset.is_file() or any(
                p.startswith('.') for p in asset.relative_to(front).parts):
                return self.reply({'error':'找不到资源。'},404)
            content = asset.read_bytes()
            if self.server.desktop and asset == front/'index.html':
                content = content.replace(b'<head>',f'<head><meta name="batch-session" content="{store.instance}">'.encode(),1)
            return self.reply(content,mime=mimetypes.guess_type(asset.name)[0] or 'application/octet-stream')
        body = self.body()
        if path == '/api/page' and self.server.desktop and body.get('instance') == store.instance:
            return self.server.watch_page(self)
        if path in ('/api/export-zip','/api/download'):
            as_zip = path == '/api/export-zip'
            started = False
            def send(stream,name,size):
                nonlocal started
                started = True
                self.send_response(200)
                self.send_header('Content-Type','application/zip' if as_zip else 'application/octet-stream')
                self.send_header('Content-Disposition',f'attachment; filename="{name}"')
                self.send_header('Content-Length',str(size))
                self.send_header('Cache-Control','no-store')
                self.send_header('X-Content-Type-Options','nosniff')
                self.end_headers()
                shutil.copyfileobj(stream,self.wfile)
                self.wfile.flush()
            try:
                store.download(body,as_zip,send=send)
            except Exception:
                if not started:
                    raise
                # Headers already sent. A JSON error would corrupt the download.
                logging.exception('下载传输或回执失败 · %s · %s',path,body.get('itemId') or body.get('ids'))
                self.close_connection = True
            return
        if path in ('/api/open-output','/api/open-sync-directory'):
            if path == '/api/open-sync-directory':
                folder = confirmed_folder(body,store.get_settings(),store.export_key)
            else:
                folder = body.get('output')
                if not isinstance(folder,str) or not folder:
                    raise ValueError('请选择本次已导出的目录。')
                with store.lock:
                    delivered = store.db.execute('SELECT 1 FROM deliveries WHERE folder=? LIMIT 1',(folder,)).fetchone()
                destination = Path(folder)
                if not delivered or not destination.is_dir() or str(destination.resolve())!=folder:
                    raise ValueError('导出目录已移动或不可用，请核对弹窗中的路径。')
            try:
                if os.name == 'nt':
                    os.startfile(folder)
                else:
                    opener = '/usr/bin/open' if sys.platform=='darwin' else 'xdg-open'
                    subprocess.run([opener,folder],check=True,timeout=10)
            except (OSError,subprocess.SubprocessError) as exc:
                raise ValueError('系统未能打开目录，可以按弹窗中的路径前往。') from exc
            return self.reply({'opened':True})
        if path == '/api/validate':
            try:
                result = store.validate_draft(body)
            except (ValueError, KeyError, TypeError) as exc:
                result = {'errors':[str(exc)],'warnings':[]}
            return self.reply(result)
        routes = {'/api/lab-inputs':self.server.lab.inputs, '/api/lab-start':self.server.lab.start,
                  '/api/lab-tasks':self.server.lab.request, '/api/lab-save':self.server.lab.save,
                  '/api/level-read':lambda b:level_table.read(store,b),
                  '/api/level-preview':lambda b:level_table.write(store,b),
                  '/api/level-apply':lambda b:level_table.write(store,b,True),
                  '/api/simulate':lambda b:experiment.simulate(store,b), '/api/strategies':lambda b:experiment.options(store), '/api/assess':lambda b:assessment.assess(store,b),'/api/settings':store.update_settings, '/api/import':store.import_sources,
                  '/api/jobs':store.create_job,'/api/preflight':store.preflight,'/api/pick-directory':pick_directory,
                  '/api/presets/save':store.save_preset,'/api/presets/rename':store.rename_preset,
                  '/api/presets/delete':store.delete_preset,'/api/presets/load':store.load_preset,'/api/presets/preflight':store.preflight_presets,
                  '/api/presets/jobs':store.create_preset_jobs,'/api/control':store.control,'/api/edit':store.edit,
                  '/api/crop-center':store.center_crop,'/api/crop-repair':store.repair_crop,
                  '/api/sync-preview':store.preview_sync,'/api/sync-confirm':store.confirm_sync,
                  '/api/version-preview':store.preview_version,'/api/version-export':store.export_version,
                  '/api/export':store.export,'/api/export-preview':store.preview_export,'/api/history':store.import_history}
        if path not in routes:
            return self.reply({'error':'找不到接口。'},404)
        result = routes[path](body)
        if path == '/api/sync-confirm':
            result['folders'] = completed_folders(result['rows'],store.export_key)
        self.server.scheduler.wake.set()
        self.reply(result)

    def handle_request(self):
        try:
            self.serve()
        except (BrokenPipeError,ConnectionResetError):
            return
        except PermissionError as exc:
            self.reply({'error':str(exc)},HTTPStatus.FORBIDDEN)
        except PartialCropExport as exc:
            self.reply({'error':str(exc),'partialExport':exc.receipt},HTTPStatus.BAD_REQUEST)
        except (ValueError,KeyError,TypeError,OSError) as exc:
            self.reply({'error':str(exc)},HTTPStatus.BAD_REQUEST)
        except Exception:
            traceback.print_exc()
            self.reply({'error':'本地服务处理失败，详情见启动终端。'},500)

    do_GET = do_POST = do_HEAD = handle_request

class ProfileBusy(ValueError):
    pass

def acquire_profile(data):
    data.mkdir(parents=True,exist_ok=True)
    stream = (data / '.server.lock').open('a+b')
    try:
        if os.name == 'nt':
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(stream,fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        stream.close()
        if exc.errno not in (errno.EAGAIN,errno.EWOULDBLOCK,errno.EACCES):
            raise
        raise ProfileBusy('此数据目录已有运行中的服务。') from exc
    return stream

def existing_port(info):
    # A simultaneous launch may hold the profile while still opening the database.
    deadline = time.monotonic() + 3
    while True:
        try:
            record = json.loads(info.read_text(encoding='utf-8'))
            if not isinstance(record,dict) or not record.get('instance'):
                raise ValueError('服务标识无效')
            port = record.get('port')
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError('端口无效')
            # Never follow redirects or open an address supplied by the data directory.
            connection = HTTPConnection('127.0.0.1',port,timeout=1)
            try:
                connection.request('GET','/api/instance',headers={'X-Batch-Launch':record['instance']})
                response = connection.getresponse()
                state = json.loads(response.read(256))
                if response.status != 200 or not isinstance(state,dict) or state.get('instance') != record['instance']:
                    raise ValueError('工作台标识不匹配')
                if state.get('apiVersion') != API_VERSION:
                    raise ValueError('旧版工作台仍在运行，请先保存草稿，等待任务完成后关闭原服务。')
                return port,state
            finally:
                connection.close()
        except (OSError,ValueError,HTTPException) as exc:
            if time.monotonic() >= deadline:
                raise ValueError(f'数据目录正在使用，无法确认工作台地址（{exc}）。请稍后重试，'
                                 '若仍无响应，请在原服务终端按 Ctrl+C 后重新启动。') from exc
            time.sleep(0.15)

def main():
    parser = argparse.ArgumentParser(description='Tile Family 批量造关工具')
    parser.add_argument('--port',type=int,default=0)
    parser.add_argument('--data',type=Path,help='保存批次、历史记录和设置的数据目录')
    parser.add_argument('--desktop',action='store_true',help='跟随网页退出，不主动打开浏览器')
    parser.add_argument('--open',action='store_true',help='启动后打开默认浏览器')
    parser.add_argument('--verbose',action='store_true')
    args = parser.parse_args()
    data = (args.data or ROOT / '运行数据').expanduser().resolve()
    if args.open:
        data.mkdir(parents=True,exist_ok=True)
        with (data/'.launch.lock').open('a+b') as gate:
            if sys.platform=='darwin':
                import fcntl
                try:
                    fcntl.flock(gate,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:
                    print('正在打开工作台。')
                    return
            return run(args,data,gate)
    return run(args,data,None)


def run(args,data,gate):
    info = data / '.workbench.json'
    try:
        profile = acquire_profile(data)
    except ProfileBusy:
        if not args.open:
            raise
        port,state = existing_port(info)
        url = f'http://127.0.0.1:{port}/'
        print(url,flush=True)
        open_tool_page(url,state['instance'],state['pages'])
        if state['desktop'] and not state['pages']:
            # Keep concurrent clicks coalesced until the new tab connects.
            for _ in range(25):
                time.sleep(.1)
                if existing_port(info)[1]['pages']:
                    break
        return
    with profile:
        info.unlink(missing_ok=True)
        preferred = args.port or (56689 if not args.data else 0)
        try:
            local = LocalServer(('127.0.0.1',preferred),Handler)
        except OSError as exc:
            if args.port or not preferred or exc.errno!=errno.EADDRINUSE:
                raise
            local = LocalServer(('127.0.0.1',0),Handler)
        with local as server:
            server.desktop = args.open or args.desktop
            store = Store(data, default_output=ROOT / '输出模板' if not args.data else None)
            server.store = store
            server.verbose = args.verbose
            server.lab = lab.Lab(store)
            server.scheduler = Scheduler(store)
            try:
                with info.open('x',encoding='utf-8') as stream:
                    stream.write(dump({'port':server.server_port,'instance':store.instance}))
                signal.signal(signal.SIGTERM,lambda *_:threading.Thread(target=server.shutdown,daemon=True).start())
                url = f'http://127.0.0.1:{server.server_port}/'
                print(url,flush=True)
                if args.open:
                    def launch():
                        try:
                            open_tool_page(url,store.instance,0)
                            # Cover the window between browser launch and the first page connection.
                            for _ in range(25):
                                if server.pages or server.closing.wait(.1):
                                    break
                        finally:
                            gate.close()
                    threading.Thread(target=launch,daemon=True).start()
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
                server.scheduler.close()
                server.lab.close()
                try:
                    store.flush_download_receipt()
                finally:
                    store.db.close()
                    info.unlink(missing_ok=True)

if __name__ == '__main__':
    multiprocessing.freeze_support()
    try:
        main()
    except (ValueError,OSError) as exc:
        sys.exit(str(exc))
