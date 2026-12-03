const skinIds = /*CATALOG*/;
const applySkin = (value, remember = false) => {
    const skin = skinIds.includes(value) ? value : 'kitty';
    document.documentElement.dataset.appSkin = skin;
    const picker = document.getElementById('app-skin-select');
    if (picker) picker.value = skin;
    try { localStorage.setItem('pdf2zh-skin', skin); } catch (_) {}
    if (remember && window.chrome?.webview) window.chrome.webview.postMessage({action:'set_skin',skin});
};
window.__pdf2zhApplySkin = applySkin;
let savedSkin = window.__pdf2zhInitialSkin;
if (!savedSkin) { try { savedSkin = localStorage.getItem('pdf2zh-skin'); } catch (_) {} }
applySkin(savedSkin || 'kitty');
if (!window.__pdf2zhSkinListener) {
    window.__pdf2zhSkinListener = true;
    document.addEventListener('change', event => {
        if (event.target.id === 'app-skin-select') applySkin(event.target.value, true);
    });
}
// Gradio may mount HTML components after this controller runs.
const skinObserver = new MutationObserver(() => {
    const picker = document.getElementById('app-skin-select');
    if (picker) { picker.value = document.documentElement.dataset.appSkin; skinObserver.disconnect(); }
});
skinObserver.observe(document.body, {childList:true,subtree:true});
