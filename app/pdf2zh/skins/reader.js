if (!window.__pdf2zhReader) {
    window.__pdf2zhReader = true;
    let stage, timer, last, imageObserver, sizeObserver, frame, mode = 'width', zoom = 100, restoring = false;
    const pages = () => [...stage.querySelectorAll('.pdf-continuous-page')];
    const position = () => {
        const list = pages();
        const top = stage.getBoundingClientRect().top + 12;
        let low=0,high=list.length-1;
        while(low<high){const middle=(low+high)>>1;if(list[middle].getBoundingClientRect().bottom>top)high=middle;else low=middle+1;}
        const page = list[low];
        if (!page) return {page:1,offset:0};
        return {page:Number(page.dataset.page),offset:Math.max(0,Math.min(1,(top-page.getBoundingClientRect().top)/page.offsetHeight))};
    };
    const restore = value => {
        const list = pages(), page = list[Math.min(list.length-1,Math.max(0,(value.page || 1)-1))];
        if (page) stage.scrollTop += page.getBoundingClientRect().top-stage.getBoundingClientRect().top-12+(value.offset || 0)*page.offsetHeight;
    };
    const showPage = value => {
        const label = document.querySelector('#preview-page-info p');
        const pageText=`第 ${value.page} / ${stage.dataset.pdfTotal} 页 · 连续阅读`;
        if (label && label.textContent!==pageText) label.textContent=pageText;
        document.querySelectorAll('[data-reader-fit]').forEach(b => b.setAttribute('aria-pressed',String(b.dataset.readerFit===mode)));
    };
    const save = () => {
        if (!stage?.isConnected || restoring) return;
        const value = {...position(),zoom,mode};
        last = {...value,group:stage.dataset.readingGroup};
        showPage(value);
        fetch('/pdf2zh-reading/'+stage.dataset.document,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(value),keepalive:true}).catch(()=>{});
    };
    const resize = () => {
        if (!stage?.isConnected) return;
        const value = position();
        const image = stage.querySelector('img');
        if (mode==='width') zoom=100;
        if (mode==='page' && image) zoom=Math.min(100,Math.max(10,(stage.clientHeight-62)/(stage.clientWidth-24)*Number(image.getAttribute('width'))/Number(image.getAttribute('height'))*100));
        stage.style.setProperty('--pdf-zoom',zoom+'%');
        restore(value); showPage(value);
        stage.querySelectorAll('img[data-active="1"]').forEach(loadImage);
    };
    const loadImage = image => {
        const expected=image.getBoundingClientRect().width*(devicePixelRatio||1)/Number(image.getAttribute('width'));
        const scale=expected>2.7 ? 3.2 : expected>1.8 ? 2.7 : 1.8;
        const url=image.dataset.pageSrc+'?scale='+scale;
        if(image.getAttribute('src')!==url)image.src=url;
    };
    window.__pdf2zhZoomPreview = z => {if(!stage)return;mode='manual';zoom=Number(z);resize();save();};
    document.addEventListener('click', event => {
        const button=event.target.closest('[data-reader-fit]');
        if(button && stage) {mode=button.dataset.readerFit;resize();save();}
    });
    const attach = async () => {
        const next=document.querySelector('#document-preview .pdf-page-stage');
        if(!next || next===stage)return;
        const previous=last;
        imageObserver?.disconnect();sizeObserver?.disconnect();clearTimeout(timer);cancelAnimationFrame(frame);
        stage=next;restoring=true;
        const current=stage;
        stage.addEventListener('scroll',()=>{if(restoring)return;cancelAnimationFrame(frame);frame=requestAnimationFrame(()=>showPage(position()));clearTimeout(timer);timer=setTimeout(save,350);},{passive:true});
        sizeObserver=new ResizeObserver(()=>{if(current===stage && !restoring)resize();});sizeObserver.observe(stage);
        imageObserver=new IntersectionObserver(entries=>{
            if(current!==stage)return;
            for(const entry of entries){const image=entry.target;image.dataset.active=entry.isIntersecting?'1':'0';if(entry.isIntersecting)loadImage(image);else image.removeAttribute('src');}
        },{root:stage,rootMargin:'150% 100%'});
        stage.querySelectorAll('img').forEach(image=>{
            image.addEventListener('error',()=>{
                if(image.dataset.active!=='1'||!image.hasAttribute('src')||image.parentElement.querySelector('.pdf-page-error'))return;
                const button=document.createElement('button');button.className='pdf-page-error';button.type='button';button.textContent='页面加载失败，点击重试';
                button.onclick=()=>{button.remove();const src=image.src;image.removeAttribute('src');image.src=src;};image.parentElement.append(button);
            });
            image.addEventListener('load',()=>image.parentElement.querySelector('.pdf-page-error')?.remove());
            imageObserver.observe(image);
        });
        let value={};
        try {value=await (await fetch('/pdf2zh-reading/'+current.dataset.document)).json();} catch(_){}
        if(current!==stage)return;
        if(!value.page && previous?.group===stage.dataset.readingGroup)value=previous;
        mode=value.mode || 'width';zoom=value.zoom || 100;
        resize();restore(value);showPage(position());restoring=false;
    };
    const observer = new MutationObserver(attach);
    observer.observe(document.body,{childList:true,subtree:true});
    attach();
    document.addEventListener('change', event => {if(event.target.closest('#preview-toolbar'))save();},true);
    window.addEventListener('pagehide',save);
}
