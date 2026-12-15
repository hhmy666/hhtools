"""One local export, with a signed comparison and recoverable file replacement."""
from contextlib import ExitStack
import hashlib
import hmac
import io
import json
import os
import re
import tempfile

import board_codec
import repository_sync as files


def snapshot(path, limit):
    if not os.path.lexists(path):
        return None, None
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError(f'请检查原文件，无法安全替换：{path}')
    with ExitStack() as stack:
        buffer = io.BytesIO()
        state = files.Directory(path.parent,stack).snapshot(path.name,buffer)
        return state, buffer.getvalue() if state else None


def replacement(store, folder, name, cid, model, manifest, limit):
    owner = store.name_owner(name)
    if owner and owner[0] == cid:
        raise ValueError('当前候选已使用这个模板 ID，请直接按原名导出。')
    if owner and owner[1] != name:
        raise ValueError('原模板 ID 大小写不同，请按原 ID 调整命名规则。')
    if store.db.execute('SELECT 1 FROM sources WHERE name=? COLLATE NOCASE',(name,)).fetchone():
        raise ValueError('该 ID 属于已导入的来源模板，不能替换。')
    disks = store.db.execute('SELECT folder,candidate,sha FROM deliveries WHERE name=? COLLATE NOCASE',(name,)).fetchall()
    if owner and (len(disks)!=1 or tuple(disks[0])!=(str(folder),owner[0],owner[2])):
        raise ValueError('该 ID 未在此目录单独交付，不能替换其他目录、下载或仓库的记录。')
    old_state,old = snapshot(model,limit)
    meta_state,meta = snapshot(manifest,8*limit)
    if old is None:
        if not owner:
            raise ValueError('当前目录没有可替换的原版本。')
        old,_,_ = store.payload(store.candidate_details(owner[0],name),name,{'sha':owner[2]})
    sha = hashlib.sha256(old).hexdigest()
    if owner and sha!=owner[2]:
        raise ValueError('原模板与登记内容不同，请检查文件后重新预览。')
    previous = board_codec.decode(old)
    if previous['template_id']!=name or not previous['tiles']:
        raise ValueError('旧文件内部 ID 不符或没有牌，已停止替换。')
    if meta is not None:
        receipt = json.loads(meta)
        if (not isinstance(receipt,dict) or receipt.get('templateId')!=name or receipt.get('sha256')!=sha
                or owner and receipt.get('candidateId')!=owner[0]):
            raise ValueError('原 manifest 与模板记录不一致，已停止替换。')
    foreign = store.db.execute("""SELECT 1 FROM history_names WHERE name=? AND (sha<>? OR path<>?)
        UNION ALL SELECT 1 FROM history_files WHERE sha=? AND path<>? LIMIT 1""",
        (name,sha,str(model),sha,str(model))).fetchone()
    if foreign:
        raise ValueError('历史记录中还有其他同名文件或副本，请使用自定义名称。')
    return previous,owner,old_state,old,meta_state,meta


def register(store, folder, cid, base, name, sha, raw, owner, model, old_sha):
    db = store.db
    if owner:
        db.execute('DELETE FROM deliveries WHERE name=? AND candidate=?',(name,owner[0]))
        db.execute('DELETE FROM exports WHERE name=? AND candidate=?',(name,owner[0]))
        db.execute('DELETE FROM issued_crop_metrics WHERE name=?',(name,))
        db.execute('DELETE FROM issued_names WHERE name=?',(name,))
        # Keep independent download receipts. Retire only the displaced local copy.
        db.execute('''DELETE FROM delivered_content WHERE candidate=? AND sha=?
                      AND NOT EXISTS (SELECT 1 FROM downloads WHERE sha=?)''',(owner[0],old_sha,old_sha))
    if old_sha and db.execute('SELECT 1 FROM history_names WHERE sha=?',(old_sha,)).fetchone():
        db.execute('DELETE FROM history_files WHERE path=?',(str(model),))
        db.execute('DELETE FROM history WHERE path=? AND sha=?',(str(model),old_sha))
        db.execute('DELETE FROM history_names WHERE sha=?',(old_sha,))
        info = model.stat()
        geometry = store.candidate_details(cid)['geometry']
        store.register_history_metadata(model,sha,name,board_codec.content_digest(raw))
        db.execute('INSERT OR IGNORE INTO history VALUES(?,?,?)',(geometry,str(model),sha))
        db.execute('INSERT INTO history_files VALUES(?,?,?,?,?,?)',
                   (str(model),info.st_size,info.st_mtime_ns,info.st_ctime_ns,geometry,sha))
    store.claim_name(cid,base,name,sha)
    db.execute('''INSERT INTO deliveries VALUES(?,?,?,?,?) ON CONFLICT(candidate,folder,base)
                  DO UPDATE SET name=excluded.name,sha=excluded.sha''',(cid,str(folder),base,name,sha))
    store.record_delivery_content(cid,sha,board_codec.content_digest(raw))


def version(store, body, confirm, manifest_dir, limit, checked_board):
    with store.history_lock,store.export_lock,store.lock:
        if not body.get('previewToken'):
            raise ValueError('请先更新文件名预览。')
        folder,plans = store.confirmed_exports(body)
        cid,method = body.get('itemId'),body.get('method')
        plan = next((p for p in plans if p[0]==cid),None)
        if not plan or method not in ('auto','custom','replace'):
            raise ValueError('请选择本次导出的候选和版本方式。')
        _,base,automatic,prior = plan
        name = automatic
        if method=='custom':
            name = body.get('customName')
            if not isinstance(name,str) or not re.fullmatch('[A-Za-z0-9]{1,180}',name):
                raise ValueError('自定义名称限 1–180 个英文字母或数字。')
            taken = {p[2].lower() for p in plans if p[0]!=cid}
            actual,prior = store.export_name(cid,name,folder,taken,{})
            if actual!=name:
                raise ValueError('自定义名称已占用，请更换名称。')
            base = name
        elif method=='replace':
            name,prior = base,None
        index = folder/manifest_dir
        if index.is_symlink() or index.exists() and not index.is_dir():
            raise ValueError('manifest 必须为独立文件夹。')
        model,manifest = folder/(name+'_m.bytes'),index/(name+'.manifest.json')
        previous = owner = old_state = old = meta_state = meta = None
        if method=='replace':
            if os.path.lexists(folder/manifest.name):
                raise ValueError('存在旧版目录清单，请先核对后再替换。')
            previous,owner,old_state,old,meta_state,meta = replacement(store,folder,name,cid,model,manifest,limit)
            checked_board(previous)
        row = store.candidate_details(cid,name)
        raw,receipt,sha = store.payload(row,name,prior)
        if method=='custom':
            store.check_candidate_delivery(dict(row,source_id=row['source']),name,base,board_codec.content_digest(raw))
        old_sha = hashlib.sha256(old).hexdigest() if old else None
        stamp = [body['previewToken'],cid,method,base,name,sha,hashlib.sha256(receipt).hexdigest(),
                 owner,old_sha,old_state,meta_state]
        token = hmac.new(store.export_key,json.dumps(stamp).encode(),hashlib.sha256).hexdigest()
        if not confirm:
            return dict(versionToken=token,automatic=automatic,name=name,path=str(model),mode=row['mode'],
                        previous=previous,current=board_codec.decode(raw),missing=bool(previous and not old_state))
        supplied = body.get('versionToken')
        if not isinstance(supplied,str) or not hmac.compare_digest(supplied.encode(),token.encode()):
            raise ValueError('版本或文件已变化，请重新预览后确认。')
        index.mkdir(parents=True,exist_ok=True)
        if method!='replace':
            path = store.export_one(row,folder,base,name,prior)
            return dict(files=[path],output=str(folder))
        retained = store.name_owner(automatic)
        backups = store.data/'导出备份'
        backups.mkdir(exist_ok=True)
        files.directory_id(backups)
        warnings = []
        with ExitStack() as stack:
            destination = files.Directory(folder,stack)
            sidecars = files.Directory(index,stack)
            backup = tempfile.mkdtemp(prefix=name[:40]+'-',dir=backups)
            for path,content in ((model,old),(manifest,meta)):
                if content is not None:
                    with open(os.path.join(backup,path.name),'xb') as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                    with open(os.path.join(backup,path.name),'rb') as stream:
                        if stream.read(len(content)+1)!=content:
                            raise ValueError('旧版备份校验失败，已停止替换。')
            with store.db:
                for directory,path,content,state in ((destination,model,raw,old_state),(sidecars,manifest,receipt,meta_state)):
                    stack.enter_context(files.publish_file(directory,path.name,content,state,
                                                           hashlib.sha256(content).hexdigest(),warnings))
                store.db.execute('INSERT INTO version_replacements VALUES(?,?,?,?,?,?)',
                                 (backup,name,old_sha,cid,sha,retained[2] if retained and retained[0]==cid else None))
                register(store,folder,cid,base,name,sha,raw,owner,model,old_sha)
        return dict(files=[str(model)],output=str(folder),backup=backup,warnings=warnings)
