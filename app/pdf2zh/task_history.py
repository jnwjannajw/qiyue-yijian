"""Local task index. Contains selected metadata, never credentials or source URLs."""
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
from threading import RLock
import uuid
from pdf2zh.workbench import write_json

_lock = RLock()


def records():
    try:
        return json.loads((Path(os.environ['PDF2ZH_DATA_DIR']) / 'task-history.json').read_text(encoding='utf-8'))
    except (OSError, ValueError, KeyError):
        return []


def start(name, service, lang_from, lang_to):
    with _lock:
        row = {'id': uuid.uuid4().hex, 'name': Path(name).name if name else '链接文档',
               'service': service, 'from': lang_from, 'to': lang_to,
               'time': datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S'),
               'status': 'running', 'documents': {}}
        write_json('task-history.json', ([row] + records())[:256])
        return row['id']


_RETRY_FIELDS = ('lang_from','lang_to','page_range','page_input','prompt','threads','skip_subset_fonts','ignore_cache','vfont','use_babeldoc','glossary_enabled','glossary_text')


def save_parameters(identifier, arguments, models=None):
    params={name:arguments[name] for name in _RETRY_FIELDS if name in arguments}
    source=arguments.get('file_input') if arguments.get('file_type')=='File' else None
    with _lock:
        rows=records()
        for row in rows:
            if row['id']==identifier:
                row.update(parameters=params, source=str(source) if source else None, models=models or {})
        write_json('task-history.json',rows)


def attach_source(identifier,path):
    with _lock:
        rows=records()
        for row in rows:
            if row['id']==identifier: row['source']=str(Path(path).resolve())
        write_json('task-history.json',rows)


def finish(identifier, status, documents=None, error='', elapsed=0):
    with _lock:
        rows = records()
        for row in rows:
            if row['id'] == identifier:
                row.update(status=status, documents=documents or {}, error=error, elapsed=round(elapsed, 1))
        write_json('task-history.json', rows)


def remove(identifier):
    with _lock:
        write_json('task-history.json', [r for r in records() if r['id'] != identifier])


def choices():
    labels = {'running': '运行中', 'completed': '已完成', 'failed': '失败', 'cancelled': '已停止'}
    return [(f"{r['time']} · {r['name']} · {labels.get(r['status'], r['status'])}", r['id']) for r in records()]


def get(identifier):
    return next((r for r in records() if r['id'] == identifier), None)


def recover_interrupted():
    with _lock:
        rows = records()
        for row in rows:
            if row['status'] == 'running':
                row.update(status='failed', error='应用在任务完成前退出，可重新提交翻译。')
        write_json('task-history.json', rows)
