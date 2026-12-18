// Perp Desk desktop app: its own window (Microsoft WebView2) around the Perp Desk tracker, with a tray icon.
// - Starts the tracker in the background (no console window) if it isn't running.
// - Closing the window hides it to the tray; the tracker keeps running for alerts and your other devices.
// - Tray menu "Stop Perp Desk and exit" shuts everything down.
// - While it runs, a watchdog starts the tracker again if it stops answering.
// - Ourbit panel: the page's "Trade on Ourbit" button opens Ourbit's own trading page in a panel on the right (a second
//   WebView2; you sign in to Ourbit there and it stays signed in). Drag its left edge to resize it.
// - No Windows title bar: the page's own header is the title bar (drag it, double-click it, and its
//   minimize / maximize / close buttons talk to this window through WebView2 messages). F11 = full screen.
// Build (C# 5, built-in compiler):
//   csc /target:winexe /win32icon:perp-desk.ico /r:..\app\Microsoft.Web.WebView2.Core.dll /r:..\app\Microsoft.Web.WebView2.WinForms.dll
//       /r:System.Windows.Forms.dll /r:System.Drawing.dll /out:"..\Perp Desk.exe" app.cs
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Reflection;
using System.Text.RegularExpressions;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;

static class Program
{
    public const string Url = "http://localhost:8787";
    public static string Dir;

    [STAThread]
    static void Main()
    {
        Dir = AppDomain.CurrentDomain.BaseDirectory;
        // WebView2 libraries live in the "app" subfolder
        AppDomain.CurrentDomain.AssemblyResolve += delegate (object s, ResolveEventArgs e)
        {
            string file = Path.Combine(Dir, "app", new AssemblyName(e.Name).Name + ".dll");
            return File.Exists(file) ? Assembly.LoadFrom(file) : null;
        };
        bool created;
        using (var mutex = new Mutex(true, "PerpDeskDesktopApp", out created))
        {
            if (!created) { MessageBox.Show("Perp Desk is already open. Look for its icon in the tray (bottom right).", "Perp Desk"); return; }
            if (!File.Exists(Path.Combine(Dir, "server.py")))
            {
                MessageBox.Show("Perp Desk.exe must stay in the perp-desk folder, next to server.py.", "Perp Desk");
                return;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Ui.Run();
        }
    }

    static readonly string LogFile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PerpDesk", "app.log");

    public static void Log(string msg)
    {
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(LogFile));
            File.AppendAllText(LogFile, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "  " + msg + Environment.NewLine);
        }
        catch { }
    }

    public static bool ServerUp()
    {
        try
        {
            var req = (HttpWebRequest)WebRequest.Create(Url + "/api/info");
            req.Proxy = null;            // never send localhost through the system proxy
            req.Timeout = 3000;
            using (var r = (HttpWebResponse)req.GetResponse()) return r.StatusCode == HttpStatusCode.OK;
        }
        catch (Exception ex) { Log("server check failed: " + ex.Message); return false; }
    }

    static bool TryStart(string exe, bool hidden)
    {
        try
        {
            var psi = new ProcessStartInfo(exe, "-X utf8 server.py --no-browser");
            psi.WorkingDirectory = Dir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = hidden;
            Process.Start(psi);
            return true;
        }
        catch { return false; }
    }

    public static bool EnsureServer()
    {
        if (ServerUp()) return true;
        // the setup program ships its own Python in python\; otherwise use the one installed on this PC
        string bundled = Path.Combine(Dir, "python", "pythonw.exe");
        if (!(File.Exists(bundled) && TryStart(bundled, true)) &&
            !TryStart("pythonw", true) && !TryStart("pyw", true) && !TryStart("python", true)) return false;
        for (int i = 0; i < 60; i++) { if (ServerUp()) return true; Thread.Sleep(500); }
        return false;
    }

    // Links open in Brave when it's installed, otherwise in the default browser.
    static string BravePath()
    {
        try
        {
            foreach (var hive in new[] { Microsoft.Win32.Registry.CurrentUser, Microsoft.Win32.Registry.LocalMachine })
                using (var k = hive.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\App Paths\brave.exe"))
                {
                    string p = k == null ? null : k.GetValue("") as string;
                    if (!string.IsNullOrEmpty(p) && File.Exists(p)) return p;
                }
        }
        catch { }
        foreach (var p in new[] {
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"BraveSoftware\Brave-Browser\Application\brave.exe"),
            @"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            @"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe" })
            if (File.Exists(p)) return p;
        return null;
    }

    public static void OpenUrl(string url)
    {
        if (!(url.StartsWith("http://") || url.StartsWith("https://"))) return;
        try
        {
            string brave = BravePath();
            if (brave != null) Process.Start(new ProcessStartInfo(brave, "\"" + url.Replace("\"", "%22") + "\"") { UseShellExecute = false });
            else Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
        }
        catch (Exception ex) { Log("couldn't open " + url + ": " + ex.Message); }
    }

    public static string Get(string path)
    {
        try { using (var wc = new WebClient()) return wc.DownloadString(Url + path); } catch { return ""; }
    }

    // Watchdog: while the app runs, check the tracker every 15 s and start it again if it stopped answering
    // twice in a row (one slow answer while it's busy isn't enough). Stops once you choose "Stop Perp Desk and exit".
    static volatile bool stopping;
    static bool watching;

    public static void StartWatchdog()
    {
        if (watching) return;
        watching = true;
        var t = new Thread(delegate ()
        {
            int misses = 0;
            while (!stopping)
            {
                Thread.Sleep(15000);
                if (stopping) break;
                if (ServerUp()) { misses = 0; continue; }
                if (++misses < 2) continue;
                Log("tracker stopped answering, starting it again");
                Log("tracker restarted: " + EnsureServer());
                misses = 0;
            }
        });
        t.IsBackground = true;
        t.Start();
    }

    public static void StopServer()
    {
        stopping = true;
        try
        {
            var req = (HttpWebRequest)WebRequest.Create(Url + "/api/shutdown");
            req.Method = "POST"; req.ContentLength = 0; req.Timeout = 2000;
            req.GetResponse().Close();
        }
        catch { }
    }
}

static class Ui
{
    public static void Run() { Application.Run(new MainForm()); }
}

// "Start with Windows": an entry in your user's Run list (HKCU, no admin needed)
static class AutoStart
{
    const string Key = @"Software\Microsoft\Windows\CurrentVersion\Run", Name = "Perp Desk";
    static string Command { get { return "\"" + Application.ExecutablePath + "\""; } }

    public static bool IsOn()
    {
        try
        {
            using (var k = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(Key))
                return k != null && string.Equals(k.GetValue(Name) as string, Command, StringComparison.OrdinalIgnoreCase);
        }
        catch { return false; }
    }

    public static void Set(bool on)
    {
        try
        {
            using (var k = Microsoft.Win32.Registry.CurrentUser.CreateSubKey(Key))
            {
                if (on) k.SetValue(Name, Command);
                else if (k.GetValue(Name) != null) k.DeleteValue(Name);
            }
        }
        catch (Exception ex) { Program.Log("start with Windows: " + ex.Message); }
    }
}

static class Native
{
    [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)] public struct MINMAXINFO { public POINT ptReserved, ptMaxSize, ptMaxPosition, ptMinTrackSize, ptMaxTrackSize; }
    [StructLayout(LayoutKind.Sequential)] public struct MONITORINFO { public int cbSize; public RECT rcMonitor, rcWork; public int dwFlags; }

    [DllImport("user32.dll")] public static extern bool ReleaseCapture();
    [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll")] public static extern IntPtr MonitorFromWindow(IntPtr hWnd, uint flags);
    [DllImport("user32.dll")] public static extern bool GetMonitorInfo(IntPtr hMonitor, ref MONITORINFO info);
    [DllImport("dwmapi.dll")] public static extern int DwmSetWindowAttribute(IntPtr hWnd, int attr, ref int value, int size);
}

class MainForm : Form
{
    // No frame of our own: Windows paints a light strip there that can't be recolored. The page fills the window and
    // its outer edges ask for resizing instead ("resize:<hit code>" messages, see below).
    const int Grip = 0;
    Microsoft.Web.WebView2.WinForms.WebView2 web;
    Microsoft.Web.WebView2.Core.CoreWebView2Environment env;
    // Ourbit panel
    Microsoft.Web.WebView2.WinForms.WebView2 ob;
    Panel obPane, obBar;
    Splitter obSplit;
    Label obTitle;
    string obSym = "";
    bool obReady, obStarting;
    NotifyIcon tray;
    Label status;
    bool exiting, toldAboutTray, fullscreen;
    Rectangle fsPrevBounds;
    FormWindowState fsPrevState;

    public MainForm()
    {
        Text = "Perp Desk";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        FormBorderStyle = FormBorderStyle.None;
        StartPosition = FormStartPosition.CenterScreen;
        Size = new Size(1440, 920);
        MinimumSize = new Size(640, 480);
        BackColor = Color.FromArgb(12, 13, 12);      // the thin resize frame; recolored from the theme below
        Padding = new Padding(Grip);
        LoadPlacement();

        status = new Label();
        status.Text = "Starting Perp Desk…";
        status.ForeColor = Color.FromArgb(138, 151, 171);
        status.BackColor = Color.FromArgb(11, 15, 23);
        status.Font = new Font("Segoe UI", 12f);
        status.TextAlign = ContentAlignment.MiddleCenter;
        status.Dock = DockStyle.Fill;
        status.MouseDown += delegate (object s, MouseEventArgs a) { if (a.Button == MouseButtons.Left) DragWindow(); };
        Controls.Add(status);

        web = new Microsoft.Web.WebView2.WinForms.WebView2();
        web.Dock = DockStyle.Fill;
        web.DefaultBackgroundColor = Color.FromArgb(11, 15, 23);
        web.Visible = false;
        Controls.Add(web);
        BuildOurbitPanel();
        LoadThemeColors();   // last theme picked in the page, so the frame and start-up screen match it

        var menu = new ContextMenuStrip();
        menu.Items.Add("Open Perp Desk", null, delegate { ShowWindow(); });
        menu.Items.Add("Open in browser", null, delegate { Program.OpenUrl(Program.Url); });
        menu.Items.Add("Copy link for my other devices", null, delegate { CopyRemoteLink(); });
        var autoStart = new ToolStripMenuItem("Start with Windows");
        autoStart.Checked = AutoStart.IsOn();
        autoStart.Click += delegate { AutoStart.Set(!autoStart.Checked); autoStart.Checked = AutoStart.IsOn(); };
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add(autoStart);
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("Stop Perp Desk and exit", null, delegate { ExitAll(); });
        tray = new NotifyIcon();
        tray.Icon = Icon;
        tray.Text = "Perp Desk (watching your wallets)";
        tray.ContextMenuStrip = menu;
        tray.Visible = true;
        tray.DoubleClick += delegate { ShowWindow(); };

        Shown += OnShownAsync;
    }

    // keep taskbar minimize/restore and the window menu working without a title bar
    protected override CreateParams CreateParams
    {
        get
        {
            var cp = base.CreateParams;
            // WS_THICKFRAME lets Windows resize it from the edges (and snap it); WM_NCCALCSIZE below hides that frame
            cp.Style |= 0x00020000 /*WS_MINIMIZEBOX*/ | 0x00010000 /*WS_MAXIMIZEBOX*/ | 0x00080000 /*WS_SYSMENU*/ | 0x00040000 /*WS_THICKFRAME*/;
            return cp;
        }
    }

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        try { int round = 2; Native.DwmSetWindowAttribute(Handle, 33 /*DWMWA_WINDOW_CORNER_PREFERENCE*/, ref round, 4); } catch { }
        ApplyBorderColor();
    }

    protected override void WndProc(ref Message m)
    {
        const int WM_NCHITTEST = 0x84, WM_GETMINMAXINFO = 0x24, WM_NCCALCSIZE = 0x83;
        if (m.Msg == WM_NCCALCSIZE && m.WParam != IntPtr.Zero) { m.Result = IntPtr.Zero; return; }   // no Windows frame: the page fills the window
        if (m.Msg == WM_NCHITTEST && WindowState == FormWindowState.Normal && !fullscreen)
        {
            base.WndProc(ref m);
            long lp = m.LParam.ToInt64();
            Point p = PointToClient(new Point((short)(lp & 0xFFFF), (short)((lp >> 16) & 0xFFFF)));
            int g = 12;
            bool l = p.X < g, r = p.X >= ClientSize.Width - g, t = p.Y < g, b = p.Y >= ClientSize.Height - g;
            int hit = t && l ? 13 : t && r ? 14 : b && l ? 16 : b && r ? 17 : l ? 10 : r ? 11 : t ? 12 : b ? 15 : 0;
            if (hit != 0) m.Result = (IntPtr)hit;
            return;
        }
        if (m.Msg == WM_GETMINMAXINFO)
        {
            // maximize to the screen's work area (don't cover the taskbar)
            base.WndProc(ref m);
            var mmi = (Native.MINMAXINFO)Marshal.PtrToStructure(m.LParam, typeof(Native.MINMAXINFO));
            var mi = new Native.MONITORINFO();
            mi.cbSize = Marshal.SizeOf(typeof(Native.MONITORINFO));
            if (Native.GetMonitorInfo(Native.MonitorFromWindow(Handle, 2), ref mi))
            {
                mmi.ptMaxPosition.X = mi.rcWork.Left - mi.rcMonitor.Left;
                mmi.ptMaxPosition.Y = mi.rcWork.Top - mi.rcMonitor.Top;
                mmi.ptMaxSize.X = mi.rcWork.Right - mi.rcWork.Left;
                mmi.ptMaxSize.Y = mi.rcWork.Bottom - mi.rcWork.Top;
                Marshal.StructureToPtr(mmi, m.LParam, true);
            }
            return;
        }
        base.WndProc(ref m);
    }

    protected override void OnResize(EventArgs e)
    {
        base.OnResize(e);
        int g = (WindowState == FormWindowState.Maximized || fullscreen) ? 0 : Grip;
        if (Padding.All != g) Padding = new Padding(g);
        SendState();
    }

    void SendState()
    {
        if (web == null || web.CoreWebView2 == null) return;
        try { web.CoreWebView2.PostWebMessageAsString(fullscreen ? "fs" : WindowState == FormWindowState.Maximized ? "max" : "normal"); } catch { }
    }

    void DragWindow()
    {
        if (fullscreen) return;
        Native.ReleaseCapture();
        Native.SendMessage(Handle, 0xA1 /*WM_NCLBUTTONDOWN*/, (IntPtr)2 /*HTCAPTION*/, IntPtr.Zero);
    }

    // the page's edge strips: 10 left, 11 right, 12 top, 13 top-left, 14 top-right, 15 bottom, 16 bottom-left, 17 bottom-right
    void ResizeFromEdge(string code)
    {
        int hit;
        if (fullscreen || WindowState != FormWindowState.Normal || !int.TryParse(code, out hit) || hit < 10 || hit > 17) return;
        Native.ReleaseCapture();
        Native.SendMessage(Handle, 0xA1 /*WM_NCLBUTTONDOWN*/, (IntPtr)hit, IntPtr.Zero);
    }

    void ToggleMax()
    {
        if (fullscreen) { ToggleFullscreen(); return; }
        WindowState = WindowState == FormWindowState.Maximized ? FormWindowState.Normal : FormWindowState.Maximized;
        SavePlacement();
    }

    void ToggleFullscreen()
    {
        if (!fullscreen)
        {
            fsPrevState = WindowState;
            if (WindowState != FormWindowState.Normal) WindowState = FormWindowState.Normal;
            fsPrevBounds = Bounds;
            fullscreen = true;
            Padding = new Padding(0);
            Bounds = Screen.FromHandle(Handle).Bounds;
        }
        else
        {
            fullscreen = false;
            Bounds = fsPrevBounds;
            Padding = new Padding(Grip);
            if (fsPrevState == FormWindowState.Maximized) WindowState = FormWindowState.Maximized;
        }
        SendState();
    }

    async void OnShownAsync(object sender, EventArgs e)
    {
        Program.Log("window shown, checking tracker");
        bool ok = await System.Threading.Tasks.Task.Run(() => Program.EnsureServer());
        Program.Log("tracker ready: " + ok);
        Program.StartWatchdog();
        if (!ok)
        {
            status.Text = "Couldn't start the Perp Desk tracker. Is Python installed? Try Start Perp Desk.bat to see the error.";
            return;
        }
        try
        {
            string data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PerpDesk", "WebView2");
            Microsoft.Web.WebView2.Core.CoreWebView2Environment.SetLoaderDllFolderPath(Path.Combine(Program.Dir, "app"));
            Program.Log("creating WebView2 environment");
            env = await Microsoft.Web.WebView2.Core.CoreWebView2Environment.CreateAsync(null, data);
            Program.Log("initializing WebView2");
            await web.EnsureCoreWebView2Async(env);
            Program.Log("WebView2 ready, loading page");
            web.CoreWebView2.Settings.IsStatusBarEnabled = false;
            web.CoreWebView2.Settings.AreDevToolsEnabled = false;
            // links like HyperDash open in the normal browser
            web.CoreWebView2.NewWindowRequested += delegate (object s, Microsoft.Web.WebView2.Core.CoreWebView2NewWindowRequestedEventArgs a)
            {
                a.Handled = true;
                Program.OpenUrl(a.Uri);
            };
            // the page's title bar: drag, double-click and the window buttons
            web.CoreWebView2.WebMessageReceived += delegate (object s, Microsoft.Web.WebView2.Core.CoreWebView2WebMessageReceivedEventArgs a)
            {
                if (!a.Source.StartsWith(Program.Url)) return;
                string msg;
                try { msg = a.TryGetWebMessageAsString(); } catch { return; }
                if (msg == "drag") DragWindow();
                else if (msg == "min") WindowState = FormWindowState.Minimized;
                else if (msg == "max") ToggleMax();
                else if (msg == "close") Close();
                else if (msg == "fullscreen") ToggleFullscreen();
                else if (msg.StartsWith("resize:")) ResizeFromEdge(msg.Substring(7));
                else if (msg == "hello") SendState();
                else if (msg.StartsWith("theme:")) ApplyThemeColors(msg.Substring(6), true);
                else if (msg.StartsWith("ourbit:open:")) OpenOurbit(msg.Substring(12));
                else if (msg == "ourbit:close") CloseOurbit();
            };
            web.CoreWebView2.Navigate(Program.Url);
            web.Visible = true;
            status.Visible = false;
        }
        catch (Exception ex)
        {
            Program.Log("WebView2 failed: " + ex);
            status.Text = "Couldn't open the app window (" + ex.Message + "). Use 'Open in browser' from the tray icon.";
        }
    }

    // ---- Ourbit panel ----
    static readonly string OurbitFile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PerpDesk", "ourbit.txt");

    Button BarButton(string text, string tip, EventHandler click)
    {
        var b = new Button();
        b.Text = text; b.Dock = DockStyle.Right; b.Width = text.Length > 2 ? 120 : 36;
        b.FlatStyle = FlatStyle.Flat; b.FlatAppearance.BorderSize = 0; b.Cursor = Cursors.Hand;
        b.Font = new Font("Segoe UI", 9.5f); b.TabStop = false;
        b.Click += click;
        new ToolTip().SetToolTip(b, tip);
        return b;
    }

    void BuildOurbitPanel()
    {
        int width = 480;
        try { if (File.Exists(OurbitFile)) width = Math.Max(320, int.Parse(File.ReadAllText(OurbitFile).Trim())); } catch { }
        obPane = new Panel(); obPane.Dock = DockStyle.Right; obPane.Width = width; obPane.Visible = false;
        obSplit = new Splitter(); obSplit.Dock = DockStyle.Right; obSplit.Width = 5; obSplit.MinSize = 320; obSplit.MinExtra = 420; obSplit.Visible = false;
        obSplit.SplitterMoved += delegate
        {
            try { Directory.CreateDirectory(Path.GetDirectoryName(OurbitFile)); File.WriteAllText(OurbitFile, obPane.Width.ToString()); } catch { }
        };
        ob = new Microsoft.Web.WebView2.WinForms.WebView2(); ob.Dock = DockStyle.Fill;
        obBar = new Panel(); obBar.Dock = DockStyle.Top; obBar.Height = 34;
        obTitle = new Label(); obTitle.Dock = DockStyle.Fill; obTitle.TextAlign = ContentAlignment.MiddleLeft;
        obTitle.Font = new Font("Segoe UI Semibold", 10f); obTitle.Padding = new Padding(10, 0, 0, 0); obTitle.Text = "Ourbit";
        obBar.Controls.Add(obTitle);
        obBar.Controls.Add(BarButton("Open in browser", "Open this page in your browser", delegate { if (obReady) Program.OpenUrl(ob.CoreWebView2.Source); }));
        obBar.Controls.Add(BarButton("\u21BB", "Reload Ourbit", delegate { if (obReady) ob.CoreWebView2.Reload(); }));
        obBar.Controls.Add(BarButton("\u2715", "Close the Ourbit panel", delegate { CloseOurbit(); }));
        obPane.Controls.Add(ob);         // docking runs from the last control added: the bar goes on top, the page fills the rest
        obPane.Controls.Add(obBar);
        Controls.Add(obSplit);           // the panel sits at the right edge, the splitter just left of it, the page fills the rest
        Controls.Add(obPane);
    }

    async void OpenOurbit(string sym)
    {
        if (!Regex.IsMatch(sym, "^[A-Z0-9]{1,24}_USDT$") || env == null) return;
        string url = "https://futures.ourbit.com/exchange/" + sym.Replace("_", "");
        obSym = sym;
        obTitle.Text = "Ourbit  \u00B7  " + sym.Replace("_", "/") + " perpetual";
        obPane.Visible = true; obSplit.Visible = true;
        PostToPage("ourbit:open");
        if (!obReady)
        {
            if (obStarting) return;
            obStarting = true;
            try
            {
                await ob.EnsureCoreWebView2Async(env);       // same profile as the main window: Ourbit stays signed in
                ob.CoreWebView2.Settings.IsStatusBarEnabled = false;
                ob.CoreWebView2.Settings.AreDevToolsEnabled = false;
                // Ourbit's own links stay in the panel; anything else (sign-in with Google, etc.) gets its own pop-up window
                ob.CoreWebView2.NewWindowRequested += delegate (object s, Microsoft.Web.WebView2.Core.CoreWebView2NewWindowRequestedEventArgs a)
                {
                    Uri u;
                    if (Uri.TryCreate(a.Uri, UriKind.Absolute, out u) && (u.Host == "ourbit.com" || u.Host.EndsWith(".ourbit.com")))
                    {
                        a.Handled = true;
                        ob.CoreWebView2.Navigate(a.Uri);
                    }
                };
                obReady = true;
            }
            catch (Exception ex)
            {
                Program.Log("Ourbit panel failed: " + ex);
                obTitle.Text = "Ourbit couldn't open (" + ex.Message + ")";
                obStarting = false;
                return;
            }
            obStarting = false;
            ob.CoreWebView2.Navigate("https://futures.ourbit.com/exchange/" + obSym.Replace("_", ""));
            return;
        }
        ob.CoreWebView2.Navigate(url);
    }

    void CloseOurbit()
    {
        obPane.Visible = false; obSplit.Visible = false;
        PostToPage("ourbit:closed");
    }

    void PostToPage(string msg)
    {
        try { if (web.CoreWebView2 != null) web.CoreWebView2.PostWebMessageAsString(msg); } catch { }
    }

    void CopyRemoteLink()
    {
        string json = Program.Get("/api/info");
        int i = json.IndexOf("\"remoteUrl\": \"");
        if (i < 0) i = json.IndexOf("\"remoteUrl\":\"");
        string link = "";
        if (i >= 0) { int s = json.IndexOf('"', json.IndexOf(':', i) + 1) + 1; link = json.Substring(s, json.IndexOf('"', s) - s); }
        if (link.Length == 0) { MessageBox.Show("Tailscale link not found. Is Tailscale running?", "Perp Desk"); return; }
        Clipboard.SetText(link);
        tray.ShowBalloonTip(4000, "Link copied", link + "\nOpen it on any device signed in to your Tailscale.", ToolTipIcon.Info);
    }

    void ShowWindow() { Show(); if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal; Activate(); }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        if (!exiting && e.CloseReason == CloseReason.UserClosing)
        {
            e.Cancel = true;
            SavePlacement();
            Hide();
            if (!toldAboutTray)
            {
                tray.ShowBalloonTip(5000, "Perp Desk is still running", "It keeps watching your wallets and serving your other devices. Right-click the tray icon to stop it.", ToolTipIcon.Info);
                toldAboutTray = true;
            }
            return;
        }
        base.OnFormClosing(e);
    }

    // ---- theme colors (the page sends "bg:paper:ink:grey" when a theme is picked) ----
    static readonly string ThemeFile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PerpDesk", "theme.txt");

    Color? borderColor;

    void ApplyBorderColor()
    {
        if (borderColor == null || !IsHandleCreated) return;
        try
        {
            Color b = borderColor.Value;
            int colorref = b.R | (b.G << 8) | (b.B << 16);
            Native.DwmSetWindowAttribute(Handle, 34 /*DWMWA_BORDER_COLOR (Windows 11)*/, ref colorref, 4);
        }
        catch { }
    }

    void LoadThemeColors()
    {
        try { if (File.Exists(ThemeFile)) ApplyThemeColors(File.ReadAllText(ThemeFile).Trim(), false); } catch { }
    }

    void ApplyThemeColors(string spec, bool save)
    {
        try
        {
            string[] c = spec.Split(':');
            if (c.Length < 4) return;
            Color bg = ColorTranslator.FromHtml(c[0]), paper = ColorTranslator.FromHtml(c[1]), grey = ColorTranslator.FromHtml(c[3]);
            Color accent = c.Length > 4 ? ColorTranslator.FromHtml(c[4]) : paper;
            BackColor = bg;                       // the thin resize frame blends into the page
            if (obBar != null)
            {
                obBar.BackColor = paper; obTitle.ForeColor = ColorTranslator.FromHtml(c[2]);
                foreach (Control b in obBar.Controls) if (b is Button) { b.BackColor = paper; b.ForeColor = grey; }
                obSplit.BackColor = bg;
                ob.DefaultBackgroundColor = bg;
            }
            status.BackColor = bg;
            status.ForeColor = grey;
            web.DefaultBackgroundColor = bg;
            borderColor = accent;                 // Windows 11's window outline (white by default) in the theme's accent
            ApplyBorderColor();
            if (save)
            {
                Directory.CreateDirectory(Path.GetDirectoryName(ThemeFile));
                File.WriteAllText(ThemeFile, spec);
            }
        }
        catch (Exception ex) { Program.Log("theme colors: " + ex.Message); }
    }

    // ---- remember where the window was and how big ----
    static readonly string PlacementFile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PerpDesk", "window.txt");

    void LoadPlacement()
    {
        try
        {
            if (!File.Exists(PlacementFile)) return;
            string[] v = File.ReadAllText(PlacementFile).Trim().Split(',');
            var r = new Rectangle(int.Parse(v[0]), int.Parse(v[1]), int.Parse(v[2]), int.Parse(v[3]));
            bool onScreen = false;
            foreach (var sc in Screen.AllScreens)
            {
                var hit = Rectangle.Intersect(sc.WorkingArea, r);
                if (hit.Width >= 200 && hit.Height >= 100) onScreen = true;   // still visible on some monitor
            }
            if (!onScreen || r.Width < MinimumSize.Width || r.Height < MinimumSize.Height) return;
            StartPosition = FormStartPosition.Manual;
            Bounds = r;
            if (v.Length > 4 && v[4] == "max") WindowState = FormWindowState.Maximized;
        }
        catch (Exception ex) { Program.Log("couldn't load window position: " + ex.Message); }
    }

    void SavePlacement()
    {
        try
        {
            if (fullscreen || WindowState == FormWindowState.Minimized) return;
            Rectangle r = WindowState == FormWindowState.Maximized ? RestoreBounds : Bounds;
            Directory.CreateDirectory(Path.GetDirectoryName(PlacementFile));
            File.WriteAllText(PlacementFile, r.X + "," + r.Y + "," + r.Width + "," + r.Height + "," +
                (WindowState == FormWindowState.Maximized ? "max" : "normal"));
        }
        catch { }
    }

    protected override void OnResizeEnd(EventArgs e) { base.OnResizeEnd(e); SavePlacement(); }   // after a drag or resize

    void ExitAll()
    {
        SavePlacement();
        exiting = true;
        Program.StopServer();
        tray.Visible = false;
        tray.Dispose();
        Close();
        Application.Exit();
    }
}
