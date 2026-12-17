"""LevelId-scoped local writes with a signed, byte-specific preview."""
from contextlib import ExitStack
import csv
import hashlib
import hmac
import io
import json
from pathlib import Path
import re

import experiment
from repository_sync import Directory, make_backup, publish_file

NAME = 'config_level.csv'
PARAMS = [f'DupPara{i}' for i in range(1,11)]
REQUIRED = ['LevelId','Des','TemplateId','RandomType',*PARAMS,'StrategyGroupId','randomSeed_groupID']
METHODS = {'library':'模板库','A':'基于原模板造关','B':'基于原模板造关','C':'从零构造','D':'Tile放大模板修改'}


def table(store, stack):
    path = store.get_settings()['csv']
    if not path:
        raise ValueError('请先在设置中选择 CSV 配置目录。')
    directory = Directory(Path(path),stack)
    data = io.BytesIO()
    snapshot = directory.snapshot(NAME,data)
    if not snapshot:
        raise ValueError('配置目录缺少 config_level.csv。')
    raw = data.getvalue()
    lines = io.StringIO(raw.decode('utf-8-sig'),newline='').readlines()
    reader = csv.reader(lines,strict=True)
    records = {}
    try:
        header = next(reader,[])
        if any(header.count(k)!=1 for k in REQUIRED):
            raise ValueError('config_level 表头不完整或有重复列。')
        if not next(reader,None) or not next(reader,None):
            raise ValueError('缺少类型行或字段说明。')
        while True:
            start = reader.line_num
            row = next(reader,None)
            if row is None:
                break
            if not row:
                continue
            key = row[header.index('LevelId')].strip() if len(row)==len(header) else ''
            if not key or key in records:
                raise ValueError(f'第 {start+1} 行列数异常或 LevelId 为空、重复。')
            records[key] = (dict(zip(header,row)),start,reader.line_num)
    except csv.Error as e:
        raise ValueError(f'第 {reader.line_num} 行无法解析。{e}') from e
    return directory,snapshot,raw,lines,header,records


def read(store,body):
    with ExitStack() as stack:
        records = table(store,stack)[-1]
        if 'template' in body:
            template = body['template']
            if not isinstance(template,str) or not template.strip():
                raise ValueError('缺少原模板 ID。')
            return dict(levels=[key for key,(row,_,_) in records.items()
                                if row['TemplateId'].strip()==template.strip()])
        if body['level'] not in records:
            raise ValueError('未找到 LevelId。')
        row = records[body['level']][0]
        return dict(codes=[row[k] for k in PARAMS],template=row['TemplateId'],des=row['Des'])


def write(store,body,commit=False):
    with store.history_lock,store.export_lock,ExitStack() as stack:
        directory,snapshot,raw,lines,header,records = table(store,stack)
        query = body['query']
        library = query.get('library') is True
        if library:
            from lab import official
            plans = [(ident,None,None,None) for ident in query['ids']]
        else:
            if not query.get('previewToken'):
                raise ValueError('请更新导出预览。')
            folder,plans = store.confirmed_exports(query)
        rows,action = body['rows'],body['action']
        if action not in ('add','replace','params') or not plans or not isinstance(rows,list) or len(plans)!=len(rows):
            raise ValueError('请选择写入方式，并逐行核对模板。')
        seen,changes,errors = set(),[],[]
        ending = '\r\n' if lines[0].endswith('\r\n') else '\n'
        for index,((cid,_,name,prior),item) in enumerate(zip(plans,rows)):
            try:
                key = item['level']
                if item.get('invalid'):
                    raise ValueError(item['invalid'])
                if item['id']!=cid or not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_.-]+',key) or key in seen:
                    raise ValueError('请核对候选顺序和 LevelId，批内不能重复。')
                if (key in records)==(action=='add'):
                    raise ValueError(f'{key} 已存在，不能新增。' if action=='add' else f'{key} 不存在。')
                if library:
                    name,board,sha = official(store,cid)
                    detail = dict(mode='library',source_name=name)
                else:
                    detail = store.candidate_details(cid,name)
                    data,_,sha = store.payload(detail,name,prior)
                    dest = folder/(name+'_m.bytes')
                    if dest.is_symlink() or not dest.is_file() or dest.read_bytes()!=data:
                        raise ValueError(f'请先导出当前版本 {name}，并确认文件内容一致。')
                    board = json.loads(detail['board'])
                codes = item['codes']
                if not isinstance(codes,list) or len(codes)!=10:
                    raise ValueError(f'{key} 需要 10 档副本参数。')
                codes = [experiment.effective_code(board,code) for code in codes]
                old,start,end = records.get(key,({},len(lines),len(lines)))
                new = dict(old) if old else dict.fromkeys(header,'')
                if action=='params':
                    if old['TemplateId']!=name:
                        raise ValueError(f'{key} 引用的是 {old["TemplateId"]}，与所选模板不一致。')
                else:
                    des = item['des'].replace('{生成方式}',METHODS[detail['mode']]).replace('{原模板ID}',detail['source_name'] or name).replace('{模板ID}',name)
                    if des.lstrip().startswith(('=','+','-','@')) or any(x in des for x in '\r\n\0'):
                        raise ValueError('请使用单行纯文本描述。')
                    new.update(LevelId=key,TemplateId=name,Des=des)
                    if not old:
                        new['RandomType']='0'
                new.update(zip(PARAMS,codes))
            except (ValueError,OSError) as exc:
                errors.append(dict(index=index,reason=str(exc)))
                continue
            seen.add(key)
            changes.append(dict(id=cid,sha=sha,old=old,new=new))
            if old==new:
                continue
            buf = io.StringIO(newline='')
            csv.writer(buf,lineterminator=ending).writerow([new[k] for k in header])
            if not old and not lines[-1].endswith(('\r','\n')):
                lines.append(ending)
            if old:
                lines[start:end] = [buf.getvalue()]+['']*(end-start-1)
            else:
                lines.append(buf.getvalue())
        if not changes:
            raise ValueError('；'.join(f'第 {e["index"]+1} 行 · {e["reason"]}' for e in errors))
        payload = ''.join(lines).encode('utf-8-sig' if raw.startswith(b'\xef\xbb\xbf') else 'utf-8')
        evidence = json.dumps(['levels-v1',str(directory.path),snapshot,action,changes,errors],sort_keys=True).encode()
        token = hmac.new(store.export_key,evidence,hashlib.sha256).hexdigest()
        if not commit:
            return dict(token=token,changes=changes,errors=errors,path=str(directory.path/NAME),unchanged=payload==raw)
        if not hmac.compare_digest(token,body['token']) or payload==raw:
            raise ValueError('表格或参数已变化，或没有改动，请重新预览。')
        backup = make_backup(store.data,'levels',directory,NAME,snapshot)
        warnings = []
        with publish_file(directory,NAME,payload,snapshot,hashlib.sha256(payload).hexdigest(),warnings):
            verify = table(store,stack)[-1]
            for change in changes:
                new = change['new']
                if verify[new['LevelId']][0]!=new:
                    raise ValueError('写入回读不一致，已中止。')
        return dict(backup=backup,warnings=warnings)
