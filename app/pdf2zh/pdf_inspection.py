"""Text-layer detection only; does not perform OCR or upload any content."""
from functools import lru_cache
from pathlib import Path
import pymupdf


@lru_cache(maxsize=24)
def _inspect(path,modified,size):
    with pymupdf.open(path) as pdf:
        if pdf.needs_pass: raise ValueError('PDF 需要密码，请先解密后再导入。')
        total=len(pdf)
        if not total: raise ValueError('PDF 没有可读取页面。')
        indices=list(range(total)) if total<=80 else sorted({round(i*(total-1)/47) for i in range(48)})
        scanned=[]; empty=[]; text_pages=[]
        for index in indices:
            page=pdf[index]
            text=page.get_text('text')
            useful=sum(character.isalnum() for character in text)
            if useful>=20 and text.count('\ufffd')<max(3,len(text)*.3):
                text_pages.append(index+1);continue
            area=max(1,page.rect.get_area())
            coverage=max((pymupdf.Rect(image['bbox']).get_area()/area for image in page.get_image_info()),default=0)
            if coverage>=.45: scanned.append(index+1)
            else: empty.append(index+1)
        return {'total':total,'sampled':len(indices),'scanned':scanned,'empty':empty,'text_pages':text_pages,
                'mostly_scanned':len(scanned)>=max(1,len(indices)*.6), 'no_text':not text_pages}


def inspect_pdf(path):
    file=Path(path).resolve();info=file.stat()
    return _inspect(str(file),info.st_mtime_ns,info.st_size)


def describe(result):
    summary=f"文字层检测：已检查 {result['sampled']} / {result['total']} 页。"
    if result['scanned']:
        summary+='疑似扫描页：'+', '.join(map(str,result['scanned'][:15]))+('…' if len(result['scanned'])>15 else '')+'。建议先进行 OCR，再翻译。'
    elif result['no_text']:
        summary+='未检测到足够可提取文字，可能是图片、空白或图形文档，建议先检查或进行 OCR。'
    else: summary+='检测到可提取文字。'
    if result['empty'] and not result['no_text']: summary+=f"另有 {len(result['empty'])} 页文字较少，请检查是否为插图、空白或扫描内容。"
    return summary+' 此功能仅检测文字层，不执行 OCR，也不判断已有 OCR 文字是否准确。'
