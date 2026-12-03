"""Local glossary profiles and prompt templates with per-paragraph terminology."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
from string import Template
from pdf2zh.workbench import write_json


def parse(text):
    terms = {}
    if len(text or '') > 100000:
        raise ValueError('术语表过大，请限制在 100 KB 内。')
    for index, line in enumerate((text or '').splitlines(), 1):
        if not line.strip() or line.lstrip().startswith('#'): continue
        if '=' not in line: raise ValueError(f'第 {index} 行格式错误，请使用 原文=译文。')
        source, target = (value.strip() for value in line.split('=', 1))
        if not source or not target or max(len(source),len(target)) > 150:
            raise ValueError(f'第 {index} 行术语或译文为空、或超过 150 字。')
        if re.search(r'\{v\d+\}|</?b\d+>',source+target):
            raise ValueError('术语不能包含公式占位符。')
        key = source.casefold()
        if key in terms and terms[key] != (source,target):
            raise ValueError(f'第 {index} 行术语重复，请保留一个明确译法。')
        terms[key] = source,target
    if len(terms)>500: raise ValueError('术语表最多支持 500 条。')
    return sorted(terms.values(),key=lambda item:len(item[0]),reverse=True)


def profiles():
    try:
        return json.loads((Path(os.environ['PDF2ZH_DATA_DIR'])/'glossaries.json').read_text(encoding='utf-8'))
    except (OSError,ValueError,KeyError): return {}


def save(name,text):
    if not name.strip() or len(name)>40: raise ValueError('请填写 1–40 字的术语表名称。')
    terms=parse(text)
    data=profiles()
    if name.strip() not in data and len(data)>=30: raise ValueError('最多保存 30 个术语表。')
    data[name.strip()]='\n'.join(source+'='+target for source,target in terms)
    write_json('glossaries.json',data)
    return len(terms)


def import_file(path):
    file=Path(path)
    if file.stat().st_size>100000: raise ValueError('文件过大，请使用 100 KB 以内的 UTF-8 CSV 或 TXT。')
    text=file.read_text(encoding='utf-8-sig')
    if file.suffix.lower()=='.csv':
        rows=list(csv.reader(io.StringIO(text)))
        if rows and len(rows[0])==2 and rows[0][0].strip().casefold() in ('source','原文','术语'):
            rows=rows[1:]
        if any(len(row)!=2 for row in rows if row): raise ValueError('CSV 每行需要两列：原文、译文。')
        text='\n'.join(row[0]+'='+row[1] for row in rows if row)
    terms=parse(text)
    return '\n'.join(source+'='+target for source,target in terms)


class GlossaryTemplate(Template):
    def __init__(self,prompt,text):
        super().__init__(prompt or 'Translate the following text to ${lang_out}. Preserve formula placeholders such as {v0} and <b0>. Output only the translation.\n${text}')
        self.terms=parse(text)
        self.fingerprint=hashlib.sha256(json.dumps(self.terms,ensure_ascii=False).encode()).hexdigest()[:20]
        self.patterns=[(re.compile(r'(?<!\w)'+re.escape(source).replace(r'\ ',r'\s+')+r'(?!\w)',re.I) if source.isascii() else re.compile(re.escape(source)),source,target) for source,target in self.terms]

    def safe_substitute(self,mapping=None,**kwargs):
        values=dict(mapping or {},**kwargs)
        result=super().safe_substitute(values)
        text=values.get('text','')
        hits=[(source,target) for pattern,source,target in self.patterns if pattern.search(text)]
        if not text:
            return result+'\nTerminology version: '+self.fingerprint
        if hits:
            result+='\nUse these terminology translations when applicable; longer phrases take precedence. Preserve formulas.\n'+json.dumps(hits,ensure_ascii=False)
        return result
