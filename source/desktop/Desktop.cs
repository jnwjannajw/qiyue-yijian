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

[assembly: System.Reflection.AssemblyTitle("PDF2ZH Desktop")]
[assembly: System.Reflection.AssemblyVersion("1.9.11.0")]

static class Program {
    [STAThread] static void Main(string[] args) {
        bool created;
        bool smokeTest = Array.IndexOf(args, "--smoke-test") >= 0;
        string mutexName = smokeTest ? @"Local\PDF2ZHDesktopSmoke-" + Guid.NewGuid().ToString("N") : @"Local\PDF2ZHDesktop-1.9.11";
        using (var mutex = new Mutex(true, mutexName, out created)) {
            if (!created) { MessageBox.Show("应用已经运行，请查看任务栏。", "PDF2ZH"); return; }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new DesktopForm(smokeTest));
        }
    }
}

sealed class DesktopForm : Form {
    readonly string root = AppDomain.CurrentDomain.BaseDirectory;
    readonly string data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PDF2ZHDesktop");
    readonly bool smoke;
    WebView2 web;
    Label status;
    FlowLayoutPanel toolbar;
    Button themeButton;
    bool darkTheme;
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
        smoke = smokeTest;
        string smokeData = Environment.GetEnvironmentVariable("PDF2ZH_DESKTOP_TEST_DATA");
        if (smoke && !String.IsNullOrWhiteSpace(smokeData)) data = Path.GetFullPath(smokeData);
        Text = "PDF2ZH · PDF 论文翻译";
        Width = 1380; Height = 940; MinimumSize = new Size(900, 650);
        StartPosition = FormStartPosition.CenterScreen;
        Font = new Font("Microsoft YaHei UI", 9);
        BackColor = Color.FromArgb(244, 246, 251);
        defaultExportDirectory = LoadExportFallbackDirectory();
        var bar = new FlowLayoutPanel { Dock = DockStyle.Top, Height = 52, Padding = new Padding(22, 10, 12, 6), BackColor = Color.White, WrapContents = false };
        toolbar = bar;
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
        Controls.Add(web); Controls.Add(bar); Controls.Add(status);
        string savedTheme;
        bool useDark = false;
        try { useDark = ExportPreferences.Load(SettingsPath).TryGetValue("theme", out savedTheme) && savedTheme == "dark"; } catch { }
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
            var info = new JavaScriptSerializer().DeserializeObject(File.ReadAllText(state)) as System.Collections.Generic.Dictionary<string, object>;
            string url = "http://127.0.0.1:" + info["port"] + "/";
            var options = new CoreWebView2EnvironmentOptions("--disable-gpu");
            var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(data, "WebView2"), options);
            if (closing) return;
            await web.EnsureCoreWebView2Async(env);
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
                    Height = 760;
                    await Task.Delay(700);
                    string small = await web.ExecuteScriptAsync("JSON.stringify({width:innerWidth,height:innerHeight,overflow:getComputedStyle(document.body).overflowY,docHeight:document.documentElement.scrollHeight,exportBottom:document.getElementById('export-panel').getBoundingClientRect().bottom})");
                    File.WriteAllText(Path.Combine(data, "smoke-small.json"), small);
                    bool originalTheme = darkTheme;
                    string themeProbe = "JSON.stringify({theme:document.documentElement.dataset.appTheme,url:location.href,body:getComputedStyle(document.body).backgroundColor,card:getComputedStyle(document.querySelector('.workspace-card')).backgroundColor,heading:getComputedStyle(document.querySelector('.section-heading')).color,primary:getComputedStyle(document.getElementById('translate-action')).backgroundColor,primaryText:getComputedStyle(document.getElementById('translate-action')).color,guide:getComputedStyle(document.getElementById('usage-guide-dialog')).backgroundColor,mono:getComputedStyle(document.getElementById('export-mono')).backgroundColor,monoText:getComputedStyle(document.getElementById('export-mono')).color,image:document.querySelector('.pdf-page-stage img')?.src.length,imageFilter:document.querySelector('.pdf-page-stage img')?getComputedStyle(document.querySelector('.pdf-page-stage img')).filter:null})";
                    ApplyNativeTheme(true); await ApplyWebTheme(); await Task.Delay(250);
                    string darkSnapshot = await web.ExecuteScriptAsync(themeProbe);
                    ApplyNativeTheme(false); await ApplyWebTheme(); await Task.Delay(250);
                    string lightSnapshot = await web.ExecuteScriptAsync(themeProbe);
                    File.WriteAllText(Path.Combine(data, "smoke-theme.json"), "[" + darkSnapshot + "," + lightSnapshot + "]");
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
            string content = File.ReadAllText(path);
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
            var results = new JavaScriptSerializer().Deserialize<System.Collections.Generic.Dictionary<string, string>>(File.ReadAllText(Path.Combine(data, "last-results.json")));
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
        return new JavaScriptSerializer().Deserialize<System.Collections.Generic.Dictionary<string, string>>(File.ReadAllText(path))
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

static class Native {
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
