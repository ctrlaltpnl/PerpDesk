// Perp Desk launcher: starts the Perp Desk server (if it isn't running yet) and opens it in the browser.
// Build: csc /target:winexe /win32icon:perp-desk.ico /out:"..\Perp Desk.exe" launcher.cs
using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Threading;
using System.Windows.Forms;

static class PerpDeskLauncher
{
    const string Url = "http://localhost:8787";

    static bool ServerUp()
    {
        try
        {
            var req = (HttpWebRequest)WebRequest.Create(Url + "/api/state");
            req.Timeout = 1500;
            using (var resp = (HttpWebResponse)req.GetResponse()) return resp.StatusCode == HttpStatusCode.OK;
        }
        catch { return false; }
    }

    static bool TryStart(string exe, string dir)
    {
        try
        {
            var psi = new ProcessStartInfo(exe, "-X utf8 server.py --no-browser")
            {
                WorkingDirectory = dir,
                UseShellExecute = true,
                WindowStyle = ProcessWindowStyle.Minimized   // the minimized window is the server; close it to stop
            };
            Process.Start(psi);
            return true;
        }
        catch { return false; }
    }

    [STAThread]
    static void Main()
    {
        string dir = AppDomain.CurrentDomain.BaseDirectory;
        if (!File.Exists(Path.Combine(dir, "server.py")))
        {
            MessageBox.Show("Perp Desk.exe must stay in the perp-desk folder, next to server.py.", "Perp Desk");
            return;
        }
        if (!ServerUp())
        {
            if (!TryStart("python", dir) && !TryStart("py", dir))
            {
                MessageBox.Show("Couldn't start Perp Desk: Python wasn't found on this PC.", "Perp Desk");
                return;
            }
            for (int i = 0; i < 40 && !ServerUp(); i++) Thread.Sleep(500);
        }
        Process.Start(new ProcessStartInfo(Url) { UseShellExecute = true });
    }
}
