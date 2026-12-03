using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: System.Reflection.AssemblyTitle("七月译笺")]
[assembly: System.Reflection.AssemblyVersion("1.0.0.0")]
[assembly: System.Reflection.AssemblyDescription("七月AI工具 · PDF 论文翻译工作台")]
[assembly: System.Reflection.AssemblyMetadata("ApplicationSignature", "七月AI工具")]
[assembly: System.Reflection.AssemblyMetadata("SignatureId", "1676028cd3cdda9dba1853931ba6c155c4e4a3cd5f6de589365da1b9b5d5c296")]


static class Program {
    [STAThread] static void Main(string[] args) {
        bool created;
        bool smokeTest = Array.IndexOf(args, "--smoke-test") >= 0;
        string mutexName = smokeTest ? @"Local\PDF2ZHDesktopSmoke-" + Guid.NewGuid().ToString("N") : @"Local\PDF2ZHDesktop-1.9.11";
        using (var mutex = new Mutex(true, mutexName, out created)) {
            if (!created) {
                if (!Native.ActivateExistingWindow())
                    MessageBox.Show("应用正在启动，请稍候再试。若窗口仍未出现，请关闭旧实例后重新打开。", "PDF2ZH");
                return;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            try {
                if (!smokeTest) {
                    try { StorageMaintenance.ApplyPending(AppDomain.CurrentDomain.BaseDirectory); }
                    catch(Exception ex) {
                        string plan=Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"data-migration.json");
                        if(File.Exists(plan))File.Move(plan,plan+".failed-"+DateTime.UtcNow.Ticks);
                        MessageBox.Show("迁移未完成，原数据保留。应用将按现有数据位置继续启动。\n"+ex.Message,"数据迁移");
                    }
                }
                Application.Run(new DesktopForm(smokeTest));
            }
            catch (Exception ex) { MessageBox.Show(ex.Message, "PDF2ZH · 无法启动", MessageBoxButtons.OK, MessageBoxIcon.Error); }
        }
    }
}

sealed class DesktopForm : Form {
    protected override void WndProc(ref Message message) {
        if (message.Msg == Native.ActivateMessage) {
            Show();
            if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
            bool visibleOnScreen = false;
            foreach (var screen in Screen.AllScreens) if (screen.WorkingArea.IntersectsWith(Bounds)) visibleOnScreen = true;
            if (!visibleOnScreen) CenterToScreen();
            Activate();
        }
        base.WndProc(ref message);
    }
    readonly string root = AppDomain.CurrentDomain.BaseDirectory;
    readonly string data;
    readonly bool smoke;
    WebView2 web;
    Label status;
    FlowLayoutPanel toolbar;
    Panel topbar;
    BrandSignature signature;
    Button themeButton;
    bool darkTheme;
    string currentSkin = "kitty";
    string defaultExportDirectory;
    string SettingsPath { get { return Path.Combine(data, "desktop-settings.json"); } }
    Process backend;
    StreamWriter log;
    IntPtr job;
    bool closing;
    string state;
    string logPath;
    string lastRuntimeStatus = "";
    readonly System.Windows.Forms.Timer monitor = new System.Windows.Forms.Timer();

    public DesktopForm(bool smokeTest) {
        data = PortableStorage.Resolve(root);
        smoke = smokeTest;
        string smokeData = Environment.GetEnvironmentVariable("PDF2ZH_DESKTOP_TEST_DATA");
        if (smoke && !String.IsNullOrWhiteSpace(smokeData)) data = Path.GetFullPath(smokeData);
        PortableStorage.CheckWritable(data);
        Text = "七月译笺 · AI 论文翻译";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        Width = 1380; Height = 940; MinimumSize = new Size(900, 650);
        StartPosition = FormStartPosition.CenterScreen;
        Font = new Font("Microsoft YaHei UI", 9);
        BackColor = Color.FromArgb(244, 246, 251);
        defaultExportDirectory = LoadExportFallbackDirectory();
        var bar = new FlowLayoutPanel { Dock = DockStyle.Fill, Height = 52, Padding = new Padding(22, 10, 12, 6), BackColor = Color.White, WrapContents = false };
        toolbar = bar;
        topbar = new Panel { Dock=DockStyle.Top, Height=52, BackColor=Color.White };
        signature = new BrandSignature { Dock=DockStyle.Right, Width=196, AccessibleName="七月AI工具", AccessibleRole=AccessibleRole.StaticText };
        topbar.Controls.Add(bar);topbar.Controls.Add(signature);
        AddButton(bar, "数据管理", delegate { ShowDataManagement(); });
        AddButton(bar, "运行日志", delegate { OpenFolder(Path.Combine(data, "logs")); });
        AddButton(bar, "刷新界面", delegate { if (web != null && web.CoreWebView2 != null) web.Reload(); });
        themeButton = AddButton(bar, "暗色模式", async delegate {
            ApplyNativeTheme(!darkTheme);
            try { ExportPreferences.Remember(SettingsPath, "theme", darkTheme ? "dark" : "light"); }
            catch { status.Text = "主题已切换，但未能保存偏好。"; }
            await ApplyWebTheme();
        });
        status = new Label { Text = "●  正在准备翻译引擎，首次启动请稍候…", Dock = DockStyle.Bottom, Height = 28, Padding = new Padding(24, 5, 0, 0), ForeColor = Color.FromArgb(100, 116, 139), BackColor = Color.White };
        web = new WebView2 { Dock = DockStyle.Fill };
        Controls.Add(web); Controls.Add(topbar); Controls.Add(status);
        string savedTheme;
        bool useDark = false;
        try { useDark = ExportPreferences.Load(SettingsPath).TryGetValue("theme", out savedTheme) && savedTheme == "dark"; } catch { }
        try { string savedSkin; if (ExportPreferences.Load(SettingsPath).TryGetValue("skin", out savedSkin) && IsKnownSkin(savedSkin)) currentSkin = savedSkin; } catch { }
        ApplyNativeTheme(useDark);
        Shown += async delegate { ApplyNativeTheme(darkTheme); await StartAsync(); };
        FormClosed += delegate { Cleanup(); };
        monitor.Interval = 500;
        monitor.Tick += delegate {
            if (!closing && backend != null && backend.HasExited) {
                monitor.Stop();
                Fail(new Exception("翻译引擎已停止，请查看运行日志后重新启动应用。"));
            }
            if (!closing) ReadRuntimeStatus(false);
        };
    }
    Button AddButton(FlowLayoutPanel panel, string text, EventHandler action, bool primary = false) {
        var button = new Button { Text = text, AutoSize = true, Height = 30, FlatStyle = FlatStyle.Flat,
            BackColor = primary ? Color.FromArgb(37, 99, 235) : Color.FromArgb(244, 246, 251),
            ForeColor = primary ? Color.White : Color.FromArgb(71, 85, 105),
            Padding = new Padding(12, 3, 12, 3), Margin = new Padding(0, 0, 10, 0), Cursor = Cursors.Hand };
        button.FlatAppearance.BorderSize = 0;
        button.FlatAppearance.MouseOverBackColor = primary ? Color.FromArgb(29, 78, 216) : Color.FromArgb(232, 238, 248);
        button.Click += action; panel.Controls.Add(button);
        return button;
    }
    bool IsKnownSkin(string id) {
        if (String.IsNullOrEmpty(id)) return false;
        foreach (char c in id) if (!(c >= 'a' && c <= 'z') && !(c >= '0' && c <= '9') && c != '-' && c != '_') return false;
        try {
            var entries = new JavaScriptSerializer().DeserializeObject(PortableStorage.ReadSharedText(Path.Combine(root,"app","pdf2zh","skins","catalog.json"))) as object[];
            foreach (var entry in entries) {
                var item = entry as System.Collections.Generic.Dictionary<string, object>;
                if (Convert.ToString(item["id"]) == id) return true;
            }
        } catch { }
        return id == "kitty";
    }
    void ApplyNativeTheme(bool dark) {
        darkTheme = dark;
        BackColor = dark ? Color.FromArgb(12, 19, 33) : Color.FromArgb(244, 246, 251);
        toolbar.BackColor = status.BackColor = dark ? Color.FromArgb(19, 30, 48) : Color.White;
        status.ForeColor = dark ? Color.FromArgb(165, 180, 205) : Color.FromArgb(100, 116, 139);
        foreach (Control control in toolbar.Controls) {
            var button = control as Button;
            if (button == null) continue;
            button.BackColor = dark ? Color.FromArgb(26, 40, 61) : Color.FromArgb(244, 246, 251);
            button.ForeColor = dark ? Color.FromArgb(219, 229, 245) : Color.FromArgb(71, 85, 105);
            button.FlatAppearance.MouseOverBackColor = dark ? Color.FromArgb(39, 57, 84) : Color.FromArgb(232, 238, 248);
        }
        try {
            var skins = new JavaScriptSerializer().DeserializeObject(PortableStorage.ReadSharedText(Path.Combine(root,"app","pdf2zh","skins","catalog.json"))) as object[];
            foreach (var item in skins) {
                var skin = item as System.Collections.Generic.Dictionary<string, object>;
                if (Convert.ToString(skin["id"]) != currentSkin || !skin.ContainsKey("native")) continue;
                var palettes = (System.Collections.Generic.Dictionary<string, object>)skin["native"];
                var palette = (System.Collections.Generic.Dictionary<string, object>)palettes[dark ? "dark" : "light"];
                BackColor = ColorTranslator.FromHtml(Convert.ToString(palette["background"]));
                toolbar.BackColor = status.BackColor = ColorTranslator.FromHtml(Convert.ToString(palette["surface"]));
                status.ForeColor = ColorTranslator.FromHtml(Convert.ToString(palette["text"]));
                foreach (Control control in toolbar.Controls) {
                    var button = control as Button;
                    if (button == null) continue;
                    button.BackColor = ColorTranslator.FromHtml(Convert.ToString(palette["button"]));
                    button.ForeColor = ColorTranslator.FromHtml(Convert.ToString(palette["buttonText"]));
                    button.FlatAppearance.MouseOverBackColor = ColorTranslator.FromHtml(Convert.ToString(palette["hover"]));
                }
            }
        } catch { /* A malformed optional skin falls back to the classic native palette. */ }
        topbar.BackColor=signature.BackColor=toolbar.BackColor;
        string signatureColor=currentSkin=="kitty" ? (dark?"#f2adc7":"#9c3155") : currentSkin=="bamboo" ? (dark?"#c6dbac":"#355e42") : (dark?"#a1d8e6":"#235e72");
        signature.ForeColor=ColorTranslator.FromHtml(signatureColor);
        signature.Invalidate();
        themeButton.Text = dark ? "浅色模式" : "暗色模式";
        web.DefaultBackgroundColor = BackColor;
        if (IsHandleCreated) {
            int enabled = dark ? 1 : 0;
            try { Native.DwmSetWindowAttribute(Handle, 20, ref enabled, 4); } catch { }
        }
    }
    async Task ApplyWebTheme() {
        if (closing || web.CoreWebView2 == null) return;
        string theme = darkTheme ? "dark" : "light";
        await web.ExecuteScriptAsync("window.__pdf2zhInitialTheme='" + theme + "';if(window.__pdf2zhApplyTheme)window.__pdf2zhApplyTheme('" + theme + "');");
    }
    void ShowDataManagement() {
        using (var dialog = new Form { Text="数据空间管理", Width=650, Height=430, StartPosition=FormStartPosition.CenterParent, Font=Font, MinimizeBox=false, MaximizeBox=false }) {
            var info = new TextBox { Dock=DockStyle.Fill, Multiline=true, ReadOnly=true, ScrollBars=ScrollBars.Vertical, Text="正在统计…" };
            var buttons = new FlowLayoutPanel { Dock=DockStyle.Bottom, Height=90, Padding=new Padding(12), WrapContents=true };
            dialog.Controls.Add(info); dialog.Controls.Add(buttons);
            Action refresh = async delegate {
                info.Text="正在统计…";
                string summary=await Task.Run(()=>StorageMaintenance.Summary(data));
                if(!info.IsDisposed)info.Text=summary;
            };
            AddButton(buttons,"刷新占用",delegate { refresh(); });
            AddButton(buttons,"打开数据目录",delegate { OpenFolder(data); });
            AddButton(buttons,"清理过期临时文件",delegate {
                try {
                    if (lastRuntimeStatus.Contains("running") || lastRuntimeStatus.Contains("preparing")) { MessageBox.Show("请先结束翻译任务。"); return; }
                    var files=StorageMaintenance.CleanupCandidates(data);
                    long bytes=0; foreach(var file in files)bytes+=new FileInfo(file).Length;
                    if(files.Count==0){MessageBox.Show("没有可清理的过期临时文件。");return;}
                    if(MessageBox.Show("将清理 7 天前的临时图片、下载碎片和临时日志，共 "+files.Count+" 个，约 "+(bytes/1048576.0).ToString("F1")+" MB。\n不清理 PDF、密钥、数据库、模型或浏览器数据。", "确认清理",MessageBoxButtons.OKCancel)!=DialogResult.OK)return;
                    foreach(var file in files)File.Delete(file);
                    refresh();
                }catch(Exception ex){MessageBox.Show("未能完成清理："+ex.Message);}
            });
            AddButton(buttons,"迁移数据位置",delegate {
                using(var picker=new FolderBrowserDialog { Description="选择新数据目录的上级文件夹" }) {
                    if(picker.ShowDialog(dialog)!=DialogResult.OK)return;
                    string target=Path.Combine(picker.SelectedPath,"PDF2ZHData");
                    try {
                        StorageMaintenance.ValidateTarget(data,target);
                        if(MessageBox.Show("下次启动时将完整复制并校验数据至：\n"+target+"\n\n原目录保留作备份。确认新位置运行正常后，可手动清理旧目录。迁移期间请勿关闭程序。", "安排数据迁移",MessageBoxButtons.OKCancel)!=DialogResult.OK)return;
                        File.WriteAllText(Path.Combine(root,"data-migration.json"),new JavaScriptSerializer().Serialize(new { source=data,target=target }));
                        MessageBox.Show("已安排迁移。请结束当前任务、关闭应用后重新打开，迁移会在翻译引擎启动前进行。");
                    }catch(Exception ex){MessageBox.Show("无法安排迁移："+ex.Message);}
                }
            });
            dialog.Shown+=delegate{refresh();};dialog.ShowDialog(this);
        }
    }
    void OpenFolder(string folder) { Directory.CreateDirectory(folder); Process.Start("explorer.exe", Quote(folder)); }
    string LoadExportFallbackDirectory() {
        try {
            if (File.Exists(SettingsPath)) {
                var settings = ExportPreferences.Load(SettingsPath);
                string chosen;
                if (settings.TryGetValue("output_directory", out chosen) && !String.IsNullOrWhiteSpace(chosen) && Path.IsPathRooted(chosen)) return chosen;
            }
        } catch { }
        return Path.Combine(data, "pdf2zh_files");
    }
    static string Quote(string value) { return "\"" + value + "\""; }
    async Task StartAsync() {
        try {
            Directory.CreateDirectory(Path.Combine(data, "logs"));
            logPath = Path.Combine(data, "logs", DateTime.Now.ToString("yyyyMMdd-HHmmss") + ".log");
            log = new StreamWriter(logPath, false, new System.Text.UTF8Encoding(false)) { AutoFlush = true };
            CoreWebView2Environment.GetAvailableBrowserVersionString();
            state = Path.Combine(data, "state-" + Guid.NewGuid().ToString("N") + ".json");
            var start = new ProcessStartInfo(Path.Combine(root, "runtime", "python.exe"));
            start.Arguments = "-u " + Quote(Path.Combine(root, "backend.py")) + " --state " + Quote(state) + " --data " + Quote(data);
            start.UseShellExecute = false; start.CreateNoWindow = true;
            start.WorkingDirectory = root;
            start.RedirectStandardOutput = true; start.RedirectStandardError = true;
            start.StandardOutputEncoding = System.Text.Encoding.UTF8;
            start.StandardErrorEncoding = System.Text.Encoding.UTF8;
            start.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            start.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
            Directory.CreateDirectory(Path.Combine(data, "temp"));
            start.EnvironmentVariables["TEMP"] = Path.Combine(data, "temp");
            start.EnvironmentVariables["TMP"] = Path.Combine(data, "temp");
            backend = new Process { StartInfo = start };
            backend.OutputDataReceived += WriteLog; backend.ErrorDataReceived += WriteLog;
            job = Native.CreateKillJob();
            backend.Start();
            if (!Native.AssignProcessToJobObject(job, backend.Handle)) {
                backend.Kill(); throw new Exception("无法管理翻译引擎进程。错误码：" + Marshal.GetLastWin32Error());
            }
            backend.BeginOutputReadLine(); backend.BeginErrorReadLine();
            var timer = Stopwatch.StartNew();
            while (!File.Exists(state)) {
                if (closing) return;
                if (backend.HasExited) throw new Exception("翻译引擎启动失败。请查看日志：" + logPath);
                if (timer.Elapsed.TotalMinutes > 5) throw new Exception("启动超过五分钟，请检查模型和网络。日志：" + logPath);
                await Task.Delay(250);
            }
            var info = new JavaScriptSerializer().DeserializeObject(PortableStorage.ReadSharedText(state)) as System.Collections.Generic.Dictionary<string, object>;
            string url = "http://127.0.0.1:" + info["port"] + "/";
            var options = new CoreWebView2EnvironmentOptions("--disable-gpu");
            var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(data, "WebView2"), options);
            if (closing) return;
            await web.EnsureCoreWebView2Async(env);
            await web.CoreWebView2.AddScriptToExecuteOnDocumentCreatedAsync("window.__pdf2zhInitialSkin='" + currentSkin + "';");
            string initialTheme = darkTheme ? "dark" : "light";
            await web.CoreWebView2.AddScriptToExecuteOnDocumentCreatedAsync("window.__pdf2zhInitialTheme='" + initialTheme + "';if(document.documentElement)document.documentElement.dataset.appTheme='" + initialTheme + "';");
            web.CoreWebView2.Settings.AreDevToolsEnabled = false;
            web.CoreWebView2.DownloadStarting += ChooseExportFile;
            web.CoreWebView2.WebMessageReceived += ExportDirectoryMessage;
            web.CoreWebView2.NewWindowRequested += delegate(object sender, CoreWebView2NewWindowRequestedEventArgs e) {
                e.Handled = true;
                Uri uri; if (Uri.TryCreate(e.Uri, UriKind.Absolute, out uri) && (uri.Scheme == "https" || uri.Scheme == "http")) Process.Start(e.Uri);
            };
            web.NavigationCompleted += async delegate(object sender, CoreWebView2NavigationCompletedEventArgs e) {
                await ApplyWebTheme();
                status.Text = e.IsSuccess ? "●  已就绪   ·   上传文档，选择翻译服务，即可开始" : "页面加载失败，请查看运行日志。";
                if (smoke) {
                    await Task.Delay(5000);
                    string result = await web.ExecuteScriptAsync("JSON.stringify({title:document.title,gradio:!!document.querySelector('gradio-app'),width:innerWidth,height:innerHeight,bodyHeight:document.documentElement.scrollHeight,nodes:['workspace','settings-scroll','preview-card','document-preview','export-panel','export-actions','preview-controls'].map(id=>{const e=document.getElementById(id);if(!e)return{id,missing:true};const r=e.getBoundingClientRect();return{id,x:r.x,y:r.y,width:r.width,height:r.height,bottom:r.bottom,scroll:e.scrollHeight,parent:e.parentElement.id,parentClass:e.parentElement.className,display:getComputedStyle(e).display,flow:getComputedStyle(e).flexDirection,position:getComputedStyle(e).position,children:[...e.children].map(c=>({id:c.id,cls:c.className,width:c.getBoundingClientRect().width,height:c.getBoundingClientRect().height}))};}),text:document.body.innerText.slice(0,5000)})");
                    File.WriteAllText(Path.Combine(data, "smoke-test.json"), result);
                    using (var screenshot = File.Create(Path.Combine(data,"skin-full-preview.png"))) await web.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, screenshot);
                    var interactionResults=new System.Collections.Generic.List<string>();
                    foreach(var phase in new[]{"running","completed","failed","ready"}) {
                        await web.ExecuteScriptAsync("window.__clickTestObserver?.disconnect();window.__testMutations=0;window.__testHeartbeat=0;window.__clickTestObserver=new MutationObserver(()=>window.__testMutations++);window.__clickTestObserver.observe(document.getElementById('task-status-chip'),{childList:true,subtree:true});setTimeout(()=>window.__testHeartbeat++,40);");
                        web.CoreWebView2.PostWebMessageAsJson(new JavaScriptSerializer().Serialize(new {action="runtime_status",state=phase,message="交互回归测试",stage="测试",elapsed=68.3,idle=3,progress=.5}));
                        await Task.Delay(180);
                        var probeTask=web.ExecuteScriptAsync("(()=>{const b=document.querySelector('[data-reader-fit=width]');b.scrollIntoView({block:'center'});b.click();const r=b.getBoundingClientRect(),hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return JSON.stringify({heartbeat:window.__testHeartbeat,mutations:window.__testMutations,state:document.getElementById('task-status-chip').dataset.state,fitPressed:b.getAttribute('aria-pressed'),hit:hit===b||b.contains(hit),skinDisabled:document.getElementById('app-skin-select').disabled,startDisabled:document.getElementById('translate-action').disabled,stopDisabled:document.getElementById('cancel-action').disabled});})()");
                        if(await Task.WhenAny(probeTask,Task.Delay(3000))!=probeTask)throw new Exception("页面状态刷新阻塞了交互线程");
                        interactionResults.Add(await probeTask);
                    }
                    File.WriteAllText(Path.Combine(data,"smoke-interaction.json"),"["+String.Join(",",interactionResults)+"]");
                    await web.ExecuteScriptAsync("window.__clickTestObserver.disconnect();window.scrollTo(0,0);");
                    Height = 760;
                    await Task.Delay(700);
                    string small = await web.ExecuteScriptAsync("JSON.stringify({width:innerWidth,height:innerHeight,overflow:getComputedStyle(document.body).overflowY,docHeight:document.documentElement.scrollHeight,exportBottom:document.getElementById('export-panel').getBoundingClientRect().bottom})");
                    File.WriteAllText(Path.Combine(data, "smoke-small.json"), small);
                    await web.ExecuteScriptAsync("document.getElementById('preview-card').classList.add('preview-expanded');let s=document.querySelector('.pdf-page-stage');if(s)s.scrollTop=s.scrollHeight;");
                    await Task.Delay(900);
                    string readerSnapshot = await web.ExecuteScriptAsync("JSON.stringify((()=>{let s=document.querySelector('.pdf-page-stage');return {pages:s?.querySelectorAll('img').length,top:s?.scrollTop,height:s?.clientHeight,totalHeight:s?.scrollHeight,loaded:[...s.querySelectorAll('img')].map(i=>i.complete&&i.naturalWidth>0),panelHeight:document.getElementById('preview-card').clientHeight,viewport:innerHeight,arrows:!![...document.querySelectorAll('#preview-controls button')].find(b=>['←','→'].includes(b.textContent.trim()))};})())");
                    File.WriteAllText(Path.Combine(data,"smoke-reader.json"),readerSnapshot);
                    using (var screenshot = File.Create(Path.Combine(data,"reader-expanded.png"))) await web.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, screenshot);
                    await web.ExecuteScriptAsync("document.getElementById('preview-card').classList.remove('preview-expanded')");
                    await web.ExecuteScriptAsync("document.querySelector('[data-reader-fit=page]').click();");
                    await Task.Delay(500);
                    string fitSnapshot=await web.ExecuteScriptAsync("JSON.stringify((()=>{const s=document.querySelector('.pdf-page-stage'),p=s.querySelector('figure');return {stage:s.clientHeight,page:p.offsetHeight,pressed:document.querySelector('[data-reader-fit=page]').getAttribute('aria-pressed')};})())");
                    await web.ExecuteScriptAsync("(()=>{document.querySelector('[data-reader-fit=width]').click(); const s=document.querySelector('.pdf-page-stage');s.scrollTop=s.scrollHeight;})()");
                    await Task.Delay(600);
                    string readingSnapshot=await web.ExecuteScriptAsync("JSON.stringify({page:document.querySelector('#preview-page-info').innerText,pressed:document.querySelector('[data-reader-fit=width]').getAttribute('aria-pressed')})");
                    File.WriteAllText(Path.Combine(data,"smoke-reading-modes.json"),"["+fitSnapshot+","+readingSnapshot+"]");
                    string performanceSnapshot=await web.ExecuteScriptAsync("JSON.stringify((()=>{const s=document.querySelector('.pdf-page-stage');return {pages:s.querySelectorAll('img').length,active:s.querySelectorAll('img[data-active=\"1\"]').length,lastLoaded:s.querySelector('figure:last-child img').naturalWidth>0,errors:s.querySelectorAll('.pdf-page-error').length,history:document.body.innerText.includes('任务历史')};})())");
                    File.WriteAllText(Path.Combine(data,"smoke-performance.json"),performanceSnapshot);
                    bool originalTheme = darkTheme;
                    string themeProbe = "JSON.stringify({theme:document.documentElement.dataset.appTheme,url:location.href,body:getComputedStyle(document.body).backgroundColor,card:getComputedStyle(document.querySelector('.workspace-card')).backgroundColor,heading:getComputedStyle(document.querySelector('.section-heading')).color,primary:getComputedStyle(document.getElementById('translate-action')).backgroundColor,primaryText:getComputedStyle(document.getElementById('translate-action')).color,guide:getComputedStyle(document.getElementById('usage-guide-dialog')).backgroundColor,mono:getComputedStyle(document.getElementById('export-mono')).backgroundColor,monoText:getComputedStyle(document.getElementById('export-mono')).color,image:document.querySelector('.pdf-page-stage img')?.src.length,imageFilter:document.querySelector('.pdf-page-stage img')?getComputedStyle(document.querySelector('.pdf-page-stage img')).filter:null})";
                    ApplyNativeTheme(true); await ApplyWebTheme(); await Task.Delay(250);
                    string darkSnapshot = await web.ExecuteScriptAsync(themeProbe);
                    using (var screenshot = File.Create(Path.Combine(data,"skin-dark-preview.png"))) await web.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, screenshot);
                    ApplyNativeTheme(false); await ApplyWebTheme(); await Task.Delay(250);
                    string lightSnapshot = await web.ExecuteScriptAsync(themeProbe);
                    File.WriteAllText(Path.Combine(data, "smoke-theme.json"), "[" + darkSnapshot + "," + lightSnapshot + "]");
                    string skinProbe = "JSON.stringify({skin:document.documentElement.dataset.appSkin,selected:document.getElementById('app-skin-select').value,bg:getComputedStyle(document.body).backgroundColor,primary:getComputedStyle(document.getElementById('translate-action')).backgroundColor,overflow:document.documentElement.scrollWidth>innerWidth})";
                    await web.ExecuteScriptAsync("window.__pdf2zhApplySkin('classic')");
                    await Task.Delay(350);
                    string classicSnapshot = await web.ExecuteScriptAsync(skinProbe);
                    await web.ExecuteScriptAsync("window.__pdf2zhApplySkin('kitty')");
                    await Task.Delay(350);
                    string kittySnapshot = await web.ExecuteScriptAsync(skinProbe);
                    File.WriteAllText(Path.Combine(data, "smoke-skins.json"), "[" + classicSnapshot + "," + kittySnapshot + "]");
                    using (var screenshot = File.Create(Path.Combine(data,"skin-preview.png"))) await web.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, screenshot);
                    Width=1100;Height=750;web.ZoomFactor=1.5;await Task.Delay(700);
                    string zoomLayout=await web.ExecuteScriptAsync("JSON.stringify((()=>{const b=document.querySelector('#translate-action'),c=document.querySelector('.gradio-container');return {layout:document.documentElement.dataset.workbenchLayout,width:innerWidth,height:innerHeight,scrollWidth:document.documentElement.scrollWidth,scrollHeight:document.documentElement.scrollHeight,buttonBottom:b.getBoundingClientRect().bottom+scrollY,containerOverflow:getComputedStyle(c).overflow};})())");
                    await web.ExecuteScriptAsync("document.getElementById('preview-card').classList.add('preview-expanded');document.querySelector('.pdf-page-stage').scrollTop=999999;");await Task.Delay(350);
                    string expandedZoom=await web.ExecuteScriptAsync("JSON.stringify((()=>{const s=document.querySelector('.pdf-page-stage'),p=document.getElementById('preview-card');return {position:getComputedStyle(p).position,panel:p.clientHeight,viewport:innerHeight,stage:s.clientHeight,scrollTop:s.scrollTop};})())");
                    File.WriteAllText(Path.Combine(data,"smoke-zoom-layout.json"),"["+zoomLayout+","+expandedZoom+"]");
                    web.ZoomFactor=1;
                    await web.ExecuteScriptAsync("document.getElementById('preview-card').classList.remove('preview-expanded');document.querySelectorAll('#settings-scroll button[aria-expanded=false]').forEach(b=>b.click());");
                    string layoutProbe="JSON.stringify((()=>{const r=id=>document.getElementById(id).getBoundingClientRect();const card=document.getElementById('settings-scroll').parentElement.getBoundingClientRect(),settings=r('settings-scroll'),actions=r('actions'),chip=r('task-status-chip'),preview=r('preview-card');return {skin:document.documentElement.dataset.appSkin,theme:document.documentElement.dataset.appTheme,width:innerWidth,height:innerHeight,settingsHeight:settings.height,settingsBottom:settings.bottom,actionsTop:actions.top,actionsBottom:actions.bottom,chipTop:chip.top,cardTop:card.top,cardBottom:card.bottom,scrollWidth:document.documentElement.scrollWidth,bodyWidth:innerWidth,settingsScroll:document.getElementById('settings-scroll').scrollHeight,previewHeight:preview.height,previewBottom:preview.bottom,exportBottom:r('export-panel').bottom};})())";
                    var layoutResults=new System.Collections.Generic.List<string>();
                    var brandingResults=new System.Collections.Generic.List<object>();
                    var brandSheet=new Bitmap(588,104);var brandGraphics=Graphics.FromImage(brandSheet);int brandIndex=0;
                    foreach(var skin in new[]{"kitty","classic","bamboo"}) {
                        currentSkin=skin;
                        await web.ExecuteScriptAsync("window.__pdf2zhApplySkin('"+skin+"')");
                        foreach(bool dark in new[]{false,true}) {
                            ApplyNativeTheme(dark);await ApplyWebTheme();
                            using(var sample=new Bitmap(signature.Width,signature.Height)) {
                                signature.DrawToBitmap(sample,new Rectangle(0,0,sample.Width,sample.Height));
                                brandGraphics.DrawImage(sample,new Rectangle((brandIndex/2)*196,(brandIndex%2)*52,196,52));brandIndex++;
                            }
                            brandingResults.Add(new {skin=skin,dark=dark,signatureLeft=signature.Left,buttonsRight=toolbar.Controls[toolbar.Controls.Count-1].Right,toolbarWidth=toolbar.Width,signatureWidth=signature.Width});
                            foreach(double scale in new[]{1.0,1.25,1.5}) {
                                Width=1380;Height=900;web.ZoomFactor=scale;await Task.Delay(200);
                                layoutResults.Add(await web.ExecuteScriptAsync(layoutProbe));
                            }
                        }
                    }
                    brandGraphics.Dispose();brandSheet.Save(Path.Combine(data,"signature-preview.png"),System.Drawing.Imaging.ImageFormat.Png);brandSheet.Dispose();
                    File.WriteAllText(Path.Combine(data,"smoke-branding.json"),new JavaScriptSerializer().Serialize(brandingResults));
                    Width=960;Height=760;web.ZoomFactor=1;await Task.Delay(250);
                    layoutResults.Add(await web.ExecuteScriptAsync(layoutProbe));
                    File.WriteAllText(Path.Combine(data,"smoke-card-layout.json"),"["+String.Join(",",layoutResults)+"]");
                    using(var screenshot=File.Create(Path.Combine(data,"layout-fixed.png")))await web.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png,screenshot);
                    ApplyNativeTheme(originalTheme); await ApplyWebTheme();
                    Close();
                }
            };
            web.Source = new Uri(url + "?__theme=" + (darkTheme ? "dark" : "light"));
            monitor.Start();
        } catch (Exception ex) { if (!closing) Fail(ex); }
    }
    void WriteLog(object sender, DataReceivedEventArgs e) {
        if (e.Data == null) return;
        lock (this) { if (log != null) log.WriteLine(e.Data); }
    }
    void SendExportDirectories() {
        if (closing || web.CoreWebView2 == null) return;
        var settings = ExportPreferences.Load(SettingsPath);
        string mono, dual;
        settings.TryGetValue("mono_export_directory", out mono);
        settings.TryGetValue("dual_export_directory", out dual);
        web.CoreWebView2.PostWebMessageAsJson(new JavaScriptSerializer().Serialize(new {
            action = "export_directories", mono = mono ?? "", dual = dual ?? ""
        }));
        ReadRuntimeStatus(true);
    }
    void ReadRuntimeStatus(bool force) {
        if (closing || web.CoreWebView2 == null) return;
        try {
            string path = Path.Combine(data, "task-status.json");
            if (!File.Exists(path)) return;
            string content = PortableStorage.ReadSharedText(path);
            if (!force && content == lastRuntimeStatus) return;
            lastRuntimeStatus = content;
            var payload = new JavaScriptSerializer().Deserialize<System.Collections.Generic.Dictionary<string, object>>(content);
            status.Text = Convert.ToString(payload["message"]);
            payload["action"] = "runtime_status";
            web.CoreWebView2.PostWebMessageAsJson(new JavaScriptSerializer().Serialize(payload));
        } catch (IOException) { } catch (ArgumentException) { }
    }
    void OpenResult(string kind, bool folderOnly) {
        try {
            var results = new JavaScriptSerializer().Deserialize<System.Collections.Generic.Dictionary<string, string>>(PortableStorage.ReadSharedText(Path.Combine(data, "last-results.json")));
            string path;
            if (!results.TryGetValue(kind, out path) || !File.Exists(path) || !String.Equals(Path.GetExtension(path), ".pdf", StringComparison.OrdinalIgnoreCase)) return;
            var settings = ExportPreferences.Load(SettingsPath);
            string exported, origin;
            if (settings.TryGetValue(kind + "_last_file", out exported) && settings.TryGetValue(kind + "_last_source", out origin)
                && origin == Path.GetFileName(path) && File.Exists(exported) && File.GetLastWriteTimeUtc(exported) >= File.GetLastWriteTimeUtc(path)) path = exported;
            if (folderOnly) {
                string folder = ExportPreferences.PresetDirectory(SettingsPath, kind);
                OpenFolder(String.IsNullOrEmpty(folder) ? Path.GetDirectoryName(path) : folder);
            } else Process.Start(path);
        } catch (Exception ex) { MessageBox.Show("无法打开文件，请重新导出后重试。\n" + ex.Message, "翻译结果"); }
    }
    void ExportDirectoryMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e) {
        Uri source;
        if (web.Source == null || !Uri.TryCreate(e.Source, UriKind.Absolute, out source)
            || source.GetLeftPart(UriPartial.Authority) != web.Source.GetLeftPart(UriPartial.Authority)) return;
        try {
            var message = new JavaScriptSerializer().Deserialize<System.Collections.Generic.Dictionary<string, string>>(e.WebMessageAsJson);
            string action;
            if (!message.TryGetValue("action", out action)) return;
            if (action == "set_skin") {
                string skin;
                if (message.TryGetValue("skin", out skin) && IsKnownSkin(skin)) {
                    currentSkin = skin;
                    ExportPreferences.Remember(SettingsPath, "skin", skin);
                    ApplyNativeTheme(darkTheme);
                    // Refresh the initial value for subsequent reloads through the native bridge.
                    web.CoreWebView2.AddScriptToExecuteOnDocumentCreatedAsync("window.__pdf2zhInitialSkin='" + skin + "';");
                }
                return;
            }
            if (action == "get_export_directories") { SendExportDirectories(); return; }
            string kind;
            if ((action == "open_result" || action == "open_result_folder") && message.TryGetValue("kind", out kind) && (kind == "mono" || kind == "dual")) {
                BeginInvoke(new Action(delegate { OpenResult(kind, action == "open_result_folder"); }));
                return;
            }
            if (action != "choose_export_directory" || !message.TryGetValue("kind", out kind) || (kind != "mono" && kind != "dual")) return;
            BeginInvoke(new Action(delegate {
                try {
                    using (var dialog = new FolderBrowserDialog()) {
                        dialog.Description = kind == "mono" ? "选择译文版 PDF 的存储文件夹" : "选择双语对照 PDF 的存储文件夹";
                        dialog.SelectedPath = ExportPreferences.DirectoryFor(SettingsPath, kind, defaultExportDirectory);
                        dialog.ShowNewFolderButton = true;
                        if (dialog.ShowDialog(this) != DialogResult.OK) return;
                        string folder = Path.GetFullPath(dialog.SelectedPath);
                        string probe = Path.Combine(folder, ".pdf2zh-write-" + Guid.NewGuid().ToString("N"));
                        using (File.Create(probe)) { }
                        File.Delete(probe);
                        ExportPreferences.Remember(SettingsPath, kind + "_export_directory", folder);
                        SendExportDirectories();
                        status.Text = (kind == "mono" ? "译文版" : "双语版") + "存储位置已设置：" + folder;
                    }
                } catch (Exception ex) {
                    MessageBox.Show("无法使用该文件夹，请选择可写的位置。\n" + ex.Message, "存储位置", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                }
            }));
        } catch (Exception ex) {
            if (log != null) log.WriteLine("Export directory message failed: " + ex.GetType().Name);
        }
    }
    void TrackExport(CoreWebView2DownloadOperation operation, string chosen, string kind, string originalName) {
        status.Text = "正在导出：" + chosen;
        operation.StateChanged += delegate {
            if (closing || IsDisposed) return;
            if (operation.State == CoreWebView2DownloadState.Completed) {
                status.Text = "已导出：" + chosen;
                try {
                    ExportPreferences.Remember(SettingsPath, kind + "_last_file", chosen);
                    ExportPreferences.Remember(SettingsPath, kind + "_last_source", originalName);
                } catch { }
            }
            else if (operation.State == CoreWebView2DownloadState.Interrupted) status.Text = "导出未完成：" + operation.InterruptReason + " · 可以重新点击导出";
        };
    }
    void ChooseExportFile(object sender, CoreWebView2DownloadStartingEventArgs e) {
        // Show a modal dialog outside the WebView2 callback to avoid reentrancy.
        var deferral = e.GetDeferral();
        e.Handled = true;
        BeginInvoke(new Action(delegate {
            try {
                if (closing) { e.Cancel = true; return; }
                string filename = Path.GetFileName(e.ResultFilePath);
                string kind = ExportPreferences.Kind(filename);
                string preset = ExportPreferences.PresetDirectory(SettingsPath, kind);
                if (!String.IsNullOrEmpty(preset)) {
                    string chosen = ExportPreferences.SuggestExportPath(preset, filename);
                    e.ResultFilePath = chosen;
                    TrackExport(e.DownloadOperation, chosen, kind, filename);
                    return;
                }
                string caption = kind == "mono" ? "另存为 · 译文版 PDF" : kind == "dual" ? "另存为 · 双语对照 PDF" : "另存为 · PDF";
                using (var dialog = new SaveFileDialog()) {
                    dialog.Title = caption;
                    dialog.Filter = "PDF 文档 (*.pdf)|*.pdf";
                    dialog.DefaultExt = "pdf";
                    dialog.AddExtension = true;
                    dialog.OverwritePrompt = true;
                    dialog.CheckPathExists = true;
                    dialog.RestoreDirectory = true;
                    dialog.FileName = filename;
                    dialog.InitialDirectory = ExportPreferences.DirectoryFor(SettingsPath, kind, defaultExportDirectory);
                    if (dialog.ShowDialog(this) != DialogResult.OK) {
                        e.Cancel = true;
                        status.Text = "已取消本次导出 · 翻译结果仍保留";
                        return;
                    }
                    string chosen = Path.GetFullPath(dialog.FileName);
                    e.ResultFilePath = chosen;
                    try {
                        ExportPreferences.Remember(SettingsPath, kind + "_export_directory", Path.GetDirectoryName(chosen));
                        SendExportDirectories();
                    } catch (Exception ex) {
                        lock (this) { if (log != null) log.WriteLine("Could not remember export folder: " + ex.GetType().Name); }
                    }
                    TrackExport(e.DownloadOperation, chosen, kind, filename);
                }
            } catch (Exception ex) {
                e.Cancel = true;
                if (!closing) MessageBox.Show("无法导出到该位置，请选择其他文件夹。\n" + ex.Message, "导出 PDF", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            } finally { deferral.Complete(); }
        }));
    }
    void Fail(Exception ex) {
        status.Text = "启动失败";
        if (smoke) {
            Directory.CreateDirectory(data);
            File.WriteAllText(Path.Combine(data, "smoke-error.txt"), ex.ToString());
            Close(); return;
        }
        MessageBox.Show(ex.Message + "\n\n需要 Windows 10/11 64 位及 Microsoft Edge WebView2 Runtime。\n\n日志目录：" + Path.Combine(data, "logs"), "PDF2ZH", MessageBoxButtons.OK, MessageBoxIcon.Error);
        Close();
    }
    void Cleanup() {
        if (closing) return;
        closing = true; monitor.Stop();
        if (job != IntPtr.Zero) { Native.CloseHandle(job); job = IntPtr.Zero; }
        if (backend != null) { try { if (!backend.HasExited) backend.Kill(); backend.WaitForExit(5000); } catch {} backend.Dispose(); }
        lock (this) { if (log != null) { log.Dispose(); log = null; } }
        if (state != null && File.Exists(state)) File.Delete(state);
    }
}

public static class ExportPreferences {
    public static string PresetDirectory(string path, string kind) {
        string folder;
        if (Load(path).TryGetValue(kind + "_export_directory", out folder) && !String.IsNullOrWhiteSpace(folder)
            && Path.IsPathRooted(folder) && Directory.Exists(folder)) return folder;
        return "";
    }
    public static string SuggestExportPath(string folder, string filename) {
        filename = Path.GetFileName(filename);
        string chosen = Path.Combine(folder, filename);
        int count = 1;
        while (File.Exists(chosen) || Directory.Exists(chosen)) {
            chosen = Path.Combine(folder, Path.GetFileNameWithoutExtension(filename) + " (" + count++ + ")" + Path.GetExtension(filename));
        }
        return chosen;
    }
    public static System.Collections.Generic.Dictionary<string, string> Load(string path) {
        if (!File.Exists(path)) return new System.Collections.Generic.Dictionary<string, string>();
        return new JavaScriptSerializer().Deserialize<System.Collections.Generic.Dictionary<string, string>>(PortableStorage.ReadSharedText(path))
            ?? new System.Collections.Generic.Dictionary<string, string>();
    }
    public static string Kind(string filename) {
        if (filename.EndsWith("-mono.pdf", StringComparison.OrdinalIgnoreCase)) return "mono";
        if (filename.EndsWith("-dual.pdf", StringComparison.OrdinalIgnoreCase)) return "dual";
        return "pdf";
    }
    public static string DirectoryFor(string path, string kind, string fallback) {
        try {
            string folder;
            if (Load(path).TryGetValue(kind + "_export_directory", out folder) && Directory.Exists(folder)) return folder;
        } catch { }
        if (Directory.Exists(fallback)) return fallback;
        return Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
    }
    public static void Remember(string path, string key, string folder) {
        var settings = Load(path);
        settings[key] = folder;
        Directory.CreateDirectory(Path.GetDirectoryName(path));
        string temporary = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        File.WriteAllText(temporary, new JavaScriptSerializer().Serialize(settings), new System.Text.UTF8Encoding(false));
        if (File.Exists(path)) File.Replace(temporary, path, null); else File.Move(temporary, path);
    }
}

// Vector lettering remains crisp at high DPI and never covers the WebView or toolbar buttons.
sealed class BrandSignature : Control {
    readonly FontFamily lettering;
    public BrandSignature() {
        SetStyle(ControlStyles.UserPaint|ControlStyles.AllPaintingInWmPaint|ControlStyles.OptimizedDoubleBuffer|ControlStyles.ResizeRedraw,true);
        TabStop=false;
        string name="Microsoft YaHei UI";
        foreach(var family in FontFamily.Families) if(family.Name=="楷体" || family.Name=="KaiTi") {name=family.Name;break;}
        lettering=new FontFamily(name);
    }
    protected override void OnPaint(PaintEventArgs e) {
        base.OnPaint(e);
        e.Graphics.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        using(var path=new System.Drawing.Drawing2D.GraphicsPath()) {
            path.AddString("七月AI工具",lettering,(int)(lettering.IsStyleAvailable(FontStyle.Bold)?FontStyle.Bold:FontStyle.Regular),27,new PointF(0,0),StringFormat.GenericTypographic);
            RectangleF bounds=path.GetBounds();
            float scale=Math.Min(1,Math.Min((Width-32)/bounds.Width,(Height-18)/bounds.Height));
            using(var transform=new System.Drawing.Drawing2D.Matrix()) {
                transform.Translate((Width-bounds.Width*scale)/2-bounds.X*scale,(Height-bounds.Height*scale)/2-bounds.Y*scale-2);
                transform.Scale(scale,scale);path.Transform(transform);
            }
            var area=path.GetBounds();
            using(var fill=new System.Drawing.Drawing2D.LinearGradientBrush(area,ForeColor,ControlPaint.Light(ForeColor,.15f),15f)) e.Graphics.FillPath(fill,path);
            using(var pen=new Pen(Color.FromArgb(135,ForeColor),1.2f)) {
                float y=area.Bottom+5;
                e.Graphics.DrawBezier(pen,area.Left+5,y,area.Left+area.Width*.38f,y+4,area.Right-18,y-3,area.Right+3,y-1);
            }
        }
    }
    protected override void Dispose(bool disposing) { if(disposing)lettering.Dispose();base.Dispose(disposing); }
}

static class Native {
    public static readonly int ActivateMessage = RegisterWindowMessage("PDF2ZHDesktop.Activate.1");
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int RegisterWindowMessage(string name);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr FindWindow(string className, string title);
    [DllImport("user32.dll")] static extern bool ShowWindowAsync(IntPtr window, int command);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr window, int message, IntPtr wParam, IntPtr lParam);
    public static bool ActivateExistingWindow() {
        for (int attempt = 0; attempt < 20; attempt++) {
            IntPtr window = FindWindow(null, "七月译笺 · AI 论文翻译");
            if(window==IntPtr.Zero)window=FindWindow(null,"PDF2ZH · PDF 论文翻译");
            if (window != IntPtr.Zero) {
                ShowWindowAsync(window, IsIconic(window) ? 9 : 5);
                PostMessage(window, ActivateMessage, IntPtr.Zero, IntPtr.Zero);
                SetForegroundWindow(window);
                return true;
            }
            Thread.Sleep(100);
        }
        return false;
    }
    [DllImport("dwmapi.dll")] public static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int size);
    [StructLayout(LayoutKind.Sequential)] struct BasicLimit { public long PerProcess, PerJob; public uint Flags; public UIntPtr Min, Max; public uint Active; public UIntPtr Affinity; public uint Priority, Scheduling; }
    [StructLayout(LayoutKind.Sequential)] struct IoCounters { public ulong ReadOp, WriteOp, OtherOp, ReadBytes, WriteBytes, OtherBytes; }
    [StructLayout(LayoutKind.Sequential)] struct ExtendedLimit { public BasicLimit Basic; public IoCounters Io; public UIntPtr ProcessMemory, JobMemory, PeakProcessMemory, PeakJobMemory; }
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern IntPtr CreateJobObject(IntPtr attributes, string name);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool SetInformationJobObject(IntPtr job, int info, IntPtr data, uint length);
    [DllImport("kernel32.dll", SetLastError = true)] public static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr handle);
    public static IntPtr CreateKillJob() {
        IntPtr job = CreateJobObject(IntPtr.Zero, null);
        if (job == IntPtr.Zero) throw new Exception("无法创建应用进程组。");
        var limit = new ExtendedLimit(); limit.Basic.Flags = 0x2000;
        int size = Marshal.SizeOf(limit); IntPtr pointer = Marshal.AllocHGlobal(size);
        try {
            Marshal.StructureToPtr(limit, pointer, false);
            if (!SetInformationJobObject(job, 9, pointer, (uint)size)) { CloseHandle(job); throw new Exception("无法设置应用进程组。"); }
        } finally { Marshal.FreeHGlobal(pointer); }
        return job;
    }
}

static class StorageMaintenance {
    public static System.Collections.Generic.List<string> Files(string root) {
        var result=new System.Collections.Generic.List<string>();
        if(!Directory.Exists(root))return result;
        if((File.GetAttributes(root)&FileAttributes.ReparsePoint)!=0)throw new IOException("数据目录不能是链接。");
        result.AddRange(Directory.GetFiles(root));
        foreach(var dir in Directory.GetDirectories(root)) {
            if((File.GetAttributes(dir)&FileAttributes.ReparsePoint)!=0)throw new IOException("数据目录含链接，请先检查后再操作。");
            result.AddRange(Files(dir));
        }
        return result;
    }
    public static string Summary(string data) {
        try {
            var lines=new System.Collections.Generic.List<string>();lines.Add("当前数据目录："+data);lines.Add("");
            long total=0;
            foreach(var file in Files(data))total+=new FileInfo(file).Length;
            lines.Add("总占用："+(total/1048576.0).ToString("F1")+" MB");
            foreach(var pair in new[]{"assets|模型与字体","WebView2|界面与浏览器数据","pdf2zh_files|内部论文与结果","temp|临时文件","logs|运行日志","dependency-cache|依赖缓存"}) {
                var p=pair.Split('|');long size=0;foreach(var file in Files(Path.Combine(data,p[0])))size+=new FileInfo(file).Length;
                lines.Add(p[1]+"："+(size/1048576.0).ToString("F1")+" MB");
            }
            lines.Add("");lines.Add("清理仅处理 temp 中 7 天前的临时图片、碎片和日志；PDF 与配置不在清理范围内。");
            lines.Add("迁移将在下次启动、引擎尚未运行时进行，原目录保留作备份。");return String.Join("\r\n",lines);
        }catch(Exception ex){return "无法统计目录："+ex.Message;}
    }
    public static System.Collections.Generic.List<string> CleanupCandidates(string data) {
        var result=new System.Collections.Generic.List<string>();
        foreach(var file in Files(Path.Combine(data,"temp"))) {
            string ext=Path.GetExtension(file).ToLowerInvariant();
            if((ext==".tmp"||ext==".part"||ext==".png"||ext==".jpg"||ext==".webp"||ext==".log") && File.GetLastWriteTimeUtc(file)<DateTime.UtcNow.AddDays(-7))result.Add(file);
        }return result;
    }
    public static void ValidateTarget(string source,string target) {
        source=Path.GetFullPath(source).TrimEnd('\\');target=Path.GetFullPath(target).TrimEnd('\\');
        if(target.Equals(source,StringComparison.OrdinalIgnoreCase)||target.StartsWith(source+"\\",StringComparison.OrdinalIgnoreCase)||source.StartsWith(target+"\\",StringComparison.OrdinalIgnoreCase))throw new IOException("新旧数据目录不能重叠。");
        if(Directory.Exists(target)||File.Exists(target))throw new IOException("目标 PDF2ZHData 已存在，请选择其他位置，避免覆盖。");
    }
    static object Rebase(object value,string source,string target) {
        var map=value as System.Collections.Generic.Dictionary<string,object>;
        if(map!=null){foreach(var k in new System.Collections.Generic.List<string>(map.Keys))map[k]=Rebase(map[k],source,target);return map;}
        var list=value as object[];if(list!=null){for(int i=0;i<list.Length;i++)list[i]=Rebase(list[i],source,target);return list;}
        var text=value as string;
        if(text!=null)foreach(var prefix in new[]{source.TrimEnd('\\')+"\\",source.Replace('\\','/').TrimEnd('/')+"/"})if(text.StartsWith(prefix,StringComparison.OrdinalIgnoreCase))return target+"\\"+text.Substring(prefix.Length);
        return value;
    }
    public static void ApplyPending(string root) {
        string plan=Path.Combine(root,"data-migration.json");if(!File.Exists(plan))return;
        var json=new JavaScriptSerializer { MaxJsonLength=67108864 };var settings=json.Deserialize<System.Collections.Generic.Dictionary<string,string>>(PortableStorage.ReadSharedText(plan));
        string source=PortableStorage.Resolve(root),target=Path.GetFullPath(settings["target"]);
        if(!source.Equals(Path.GetFullPath(settings["source"]),StringComparison.OrdinalIgnoreCase))throw new IOException("迁移计划与当前数据目录不一致。");
        ValidateTarget(source,target);
        var files=Files(source);Directory.CreateDirectory(target);
        using(var progress=new Form { Text="正在迁移应用数据",Width=560,Height=140,StartPosition=FormStartPosition.CenterScreen,ControlBox=false }) {
            var label=new Label {Dock=DockStyle.Fill,Padding=new Padding(20),Text="正在复制并校验，请勿关闭…"};progress.Controls.Add(label);progress.Show();
            try {
                int index=0;
                foreach(var file in files) {
                    string destination=Path.Combine(target,file.Substring(source.TrimEnd('\\').Length+1));Directory.CreateDirectory(Path.GetDirectoryName(destination));File.Copy(file,destination,false);
                    using(var sha=System.Security.Cryptography.SHA256.Create())using(var a=File.OpenRead(file))using(var b=File.OpenRead(destination))if(Convert.ToBase64String(sha.ComputeHash(a))!=Convert.ToBase64String(sha.ComputeHash(b)))throw new IOException("校验未通过，原数据未修改。");
                    label.Text="已校验 "+(++index)+" / "+files.Count+" 个文件";Application.DoEvents();
                }
                foreach(var name in new[]{"config.json","desktop-settings.json","last-results.json","task-history.json"}) {
                    string file=Path.Combine(target,name);if(File.Exists(file))File.WriteAllText(file,json.Serialize(Rebase(json.DeserializeObject(PortableStorage.ReadSharedText(file)),source,target)));
                }
                string location=Path.Combine(root,"data-directory.txt"),pending=location+".pending";File.WriteAllText(pending,target);
                if(File.Exists(location))File.Replace(pending,location,null);else File.Move(pending,location);
                File.Delete(plan);
            }finally{progress.Close();}
        }
    }
}
