// DJ Studio Extended como programa de Windows: un solo .exe.
// Lleva dentro la aplicación. La primera vez prepara lo que necesita (Python, PyTorch...) y después
// solo arranca el servidor local, oculto, y lo muestra en su propia ventana.
// Se compila con el csc.exe que trae Windows (C# 5): ver crear_exe.ps1.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: AssemblyTitle("DJ Studio Extended")]
[assembly: AssemblyProduct("DJ Studio Extended")]
[assembly: AssemblyVersion("0.0.0.0")]     // crear_exe.py pone aquí app/version.txt

static class Entrada
{
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr h, int n);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();

    [STAThread]
    static int Main(string[] args)
    {
        AppDomain.CurrentDomain.AssemblyResolve += delegate(object s, ResolveEventArgs e)
        {
            byte[] b = Recursos.Leer(new AssemblyName(e.Name).Name + ".dll");
            return b == null ? null : Assembly.Load(b);
        };
        SetProcessDPIAware();
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        bool first;
        using (var m = new Mutex(true, "ExtendedStudioVentana", out first))
        {
            if (!first)
            {   // ya está abierto: se trae al frente
                foreach (var p in Process.GetProcessesByName(Nombre.Hoy).Concat(Process.GetProcessesByName(Nombre.Antes)))
                    if (p.Id != Process.GetCurrentProcess().Id && p.MainWindowHandle != IntPtr.Zero)
                    {
                        if (IsIconic(p.MainWindowHandle)) ShowWindow(p.MainWindowHandle, 9);
                        SetForegroundWindow(p.MainWindowHandle);
                    }
                return 0;
            }
            return Abrir(args);
        }
    }

    // Aparte, para que WebView2 no se busque antes de poder sacarlo del .exe
    static int Abrir(string[] args)
    {
        var v = new Ventana(args);
        Application.Run(v);
        return v.Codigo;
    }
}

// Hasta la versión 3.3 se llamaba «Extended Studio»: quien lo tenía conserva su carpeta y sus canciones
static class Nombre
{
    public const string Hoy = "DJ Studio Extended", Antes = "Extended Studio", Exe = Hoy + ".exe", ExeAntes = Antes + ".exe";
}

static class Recursos
{
    public static byte[] Leer(string name)
    {
        using (var s = Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
        {
            if (s == null) return null;
            var m = new MemoryStream();
            s.CopyTo(m);
            return m.ToArray();
        }
    }
}

class Aviso : Exception { public Aviso(string t) : base(t) { } }

class Ventana : Form
{
    [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr h, int a, ref int v, int n);

    static readonly Color Fondo = Color.FromArgb(11, 13, 18), Texto = Color.FromArgb(241, 244, 248), Suave = Color.FromArgb(159, 171, 187), Naranja = Color.FromArgb(255, 106, 69), Turquesa = Color.FromArgb(47, 211, 195);
    readonly Label title = new Label(), step = new Label(), hint = new Label();
    readonly Panel track = new Panel(), fill = new Panel(), box = new Panel(), logo = new Panel();
    readonly Button retry = new Button();
    readonly string[] args;
    string home, log;
    int port = 8765;
    Process server;
    Trabajo job;
    bool ready, closing;
    public int Codigo;

    public Ventana(string[] a)
    {
        args = a;
        Text = Nombre.Hoy;
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        BackColor = Fondo; ForeColor = Texto;
        Font = new Font("Segoe UI", 11);
        var area = Screen.FromPoint(Cursor.Position).WorkingArea;
        // Con CreateGraphics la ventana nacería aquí, aún pequeña, y al crecer se saldría por abajo a la derecha
        float k; using (var g = Graphics.FromHwnd(IntPtr.Zero)) k = g.DpiX / 96f;
        MinimumSize = new Size((int)(420 * k), (int)(500 * k));
        int ancho = Math.Min((int)(1440 * k), area.Width * 9 / 10), alto = Math.Min((int)(980 * k), area.Height * 9 / 10);
        StartPosition = FormStartPosition.Manual;       // el sitio que ocupa si se quita de pantalla completa
        Bounds = new Rectangle(area.X + (area.Width - ancho) / 2, area.Y + (area.Height - alto) / 2, ancho, alto);
        WindowState = FormWindowState.Maximized;
        int alza = (int)(150 * k);
        box.Size = new Size((int)(640 * k), (int)(250 * k) + alza);
        logo.SetBounds((box.Width - (int)(120 * k)) / 2, 0, (int)(120 * k), (int)(120 * k)); logo.Paint += Logo;
        foreach (var l in new[] { title, step, hint }) l.TextAlign = ContentAlignment.TopCenter;
        title.Font = new Font("Bahnschrift", 28, FontStyle.Bold); title.Text = Nombre.Hoy; title.SetBounds(0, alza - (int)(8 * k), box.Width, (int)(56 * k));
        step.SetBounds(0, alza + (int)(56 * k), box.Width, (int)(28 * k)); step.Text = "Abriendo…";
        track.SetBounds(0, alza + (int)(92 * k), box.Width, (int)(8 * k)); track.BackColor = Color.FromArgb(33, 39, 51);
        fill.SetBounds(0, 0, 0, track.Height); fill.BackColor = Naranja; track.Controls.Add(fill); track.Visible = false;
        hint.SetBounds(0, alza + (int)(112 * k), box.Width, (int)(90 * k)); hint.ForeColor = Suave; hint.Font = new Font("Segoe UI", 10);
        retry.SetBounds((box.Width - (int)(130 * k)) / 2, alza + (int)(208 * k), (int)(130 * k), (int)(38 * k)); retry.Text = "Reintentar"; retry.FlatStyle = FlatStyle.Flat; retry.BackColor = Naranja; retry.ForeColor = Color.Black; retry.Visible = false;
        retry.Click += delegate { retry.Visible = false; Empezar(); };
        box.Controls.AddRange(new Control[] { logo, title, step, track, hint, retry });
        Controls.Add(box);
        Resize += delegate { box.Location = new Point((ClientSize.Width - box.Width) / 2, (ClientSize.Height - box.Height) / 2); };
        OnResize(EventArgs.Empty);
        Shown += delegate { int on = 1; DwmSetWindowAttribute(Handle, 20, ref on, 4); Empezar(); };
        FormClosing += AlCerrar;
    }

    static void Logo(object s, PaintEventArgs e)
    {   // las cinco barras del icono
        var p = (Panel)s; float u = p.Width / 32f; e.Graphics.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        var bars = new[] { new[] { 2f, 8f }, new[] { 8f, 16f }, new[] { 14f, 26f }, new[] { 20f, 16f }, new[] { 26f, 8f } };
        for (int i = 0; i < 5; i++)
            using (var pen = new Pen(i < 2 ? Turquesa : i == 2 ? Texto : Naranja, 4 * u) { StartCap = System.Drawing.Drawing2D.LineCap.Round, EndCap = System.Drawing.Drawing2D.LineCap.Round })
                e.Graphics.DrawLine(pen, (bars[i][0] + 2) * u, (16 - bars[i][1] / 2 + 2) * u, (bars[i][0] + 2) * u, (16 + bars[i][1] / 2 - 2) * u);
    }

    string Arg(string n) { int i = Array.IndexOf(args, n); return i >= 0 && i + 1 < args.Length ? args[i + 1] : null; }
    void EnVentana(Action f) { if (!closing && IsHandleCreated) try { Invoke(f); } catch (ObjectDisposedException) { } catch (InvalidOperationException) { } }
    void Decir(string t, string h = null, double p = -1)
    {
        Anotar(t);
        EnVentana(delegate { step.Text = t; if (h != null) hint.Text = h; Barra(p); });
    }
    void Barra(double p) { track.Visible = p >= 0; if (p >= 0) fill.Width = (int)(track.Width * Math.Min(1, p)); }
    void Anotar(string t) { if (log != null) try { lock (this) File.AppendAllText(log, DateTime.Now.ToString("HH:mm:ss ") + t + "\r\n", Encoding.UTF8); } catch (IOException) { } }
    DialogResult Preguntar(string t, MessageBoxButtons b)
    {
        var r = DialogResult.Cancel;
        EnVentana(delegate { r = MessageBox.Show(this, t, Nombre.Hoy, b, MessageBoxIcon.Question); });
        return r;
    }

    void Empezar()
    {
        var t = new Thread(delegate()
        {
            try
            {
                Preparar();
                try { Arrancar(); }
                catch (Aviso)
                {
                    if (recien == null) throw;
                    Anotar("La versión " + recien + " no arranca: se vuelve a la anterior.");
                    File.WriteAllText(Path.Combine(home, "version_mala.txt"), recien); recien = null;
                    if (!server.HasExited) server.Kill();
                    Volver(); Arrancar();
                }
                EnVentana(Mostrar);
            }
            catch (Exception e)
            {
                Anotar(e.ToString());
                Codigo = 1;
                EnVentana(delegate
                {
                    step.Text = e is Aviso ? e.Message : "No se ha podido abrir."; Barra(-1); retry.Visible = true;
                    hint.Text = (e is Aviso ? "" : e.Message + "\n") + (log != null ? "Detalles en " + log : "");
                });
                if (args.Contains("--prueba")) EnVentana(Close);
            }
        });
        t.IsBackground = true; t.SetApartmentState(ApartmentState.STA); t.Start();
    }

    // ---------- Dónde está y qué versión hay ----------
    static bool EsApp(string d) { return d != null && File.Exists(Path.Combine(d, "run.py")) && File.Exists(Path.Combine(d, "app", "server.py")); }
    static string Marca(string d) { return Path.Combine(d, ".venv", "listo.txt"); }
    static Version Lee(string t) { Version v; return Version.TryParse((t ?? "").Trim(), out v) ? v : new Version(1, 0); }
    static Version Instalada(string d) { var f = Path.Combine(d, "app", "version.txt"); return Lee(File.Exists(f) ? File.ReadAllText(f) : null); }

    static void Buscar(string d, int depth, List<string> r)
    {
        try
        {
            if (File.Exists(Path.Combine(d, "Extended Studio.bat")) && EsApp(d)) { if (File.Exists(Marca(d))) r.Add(d); return; }
            if (depth > 0) foreach (var s in Directory.GetDirectories(d)) if ((File.GetAttributes(s) & FileAttributes.ReparsePoint) == 0) Buscar(s, depth - 1, r);
        }
        catch (UnauthorizedAccessException) { }
        catch (IOException) { }
    }

    string Casa()
    {
        var a = Arg("--carpeta"); if (a != null) return Path.GetFullPath(a);
        var own = Path.GetDirectoryName(Application.ExecutablePath); if (EsApp(own)) return own;
        var fake = Arg("--base");     // las pruebas usan carpetas propias en lugar de las del usuario
        var root = fake ?? Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        var std = Path.Combine(root, Nombre.Antes);     // si ya estaba instalado con el nombre antiguo, se queda donde está
        if (!EsApp(std) && !File.Exists(Path.Combine(std, "carpeta.txt")) && !Directory.Exists(Path.Combine(std, ".venv"))) std = Path.Combine(root, Nombre.Hoy);
        var note = Path.Combine(std, "carpeta.txt");
        if (File.Exists(note)) { var p = File.ReadAllText(note).Trim(); if (EsApp(p)) return p; }
        if (EsApp(std)) return std;
        Decir("Buscando si ya tienes " + Nombre.Hoy + " en este ordenador…");
        var user = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile); var found = new List<string>();
        if (fake != null) Buscar(Path.Combine(fake, "Desktop"), 4, found);
        else foreach (var d in new[] { Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), Path.Combine(user, "Downloads"), Path.Combine(user, "OneDrive") }.Distinct())
            if (Directory.Exists(d)) Buscar(d, 4, found);
        if (fake == null) foreach (var d in new[] { "C:\\", user }) try { foreach (var s in Directory.GetDirectories(d, "Extended*")) Buscar(s, 2, found); } catch (UnauthorizedAccessException) { }
        foreach (var d in found.Distinct(StringComparer.OrdinalIgnoreCase))
            if (Preguntar("Ya tienes el programa instalado aquí:\n\n" + d + "\n\n¿Uso esa copia? Conserva tus canciones y no hay que volver a descargar nada.", MessageBoxButtons.YesNo) == DialogResult.Yes)
            {
                Directory.CreateDirectory(std); File.WriteAllText(note, d); return d;
            }
        return std;
    }

    // ---------- Preparación ----------
    void Preparar()
    {
        if (home == null) home = Casa();
        Directory.CreateDirectory(home);
        log = Path.Combine(home, "registro.txt");
        try { if (File.Exists(log) && new FileInfo(log).Length > 2000000) File.Delete(log); } catch (IOException) { }
        Anotar("---- " + DateTime.Now.ToString("yyyy-MM-dd") + " " + Application.ExecutablePath);
        ElegirPuerto();

        ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072;     // TLS 1.2
        using (var zip = new ZipArchive(new MemoryStream(Recursos.Leer("programa.zip"))))
        {
            var mine = Contenida(zip, "");
            if (!EsApp(home) || (Instalada(home) < mine && !Mala(mine))) Instalar(zip, "", mine);
        }
        Actualizar();
        CopiarExe();

        string need = File.ReadAllText(Path.Combine(home, "requirements.txt")).Replace("\r", ""), done = Path.Combine(home, ".venv", "componentes.txt");
        bool ok = File.Exists(Marca(home)) && File.Exists(Path.Combine(home, "bin", "ffmpeg.exe"));
        if (ok && !File.Exists(done)) File.WriteAllText(done, Encoding.UTF8.GetString(Recursos.Leer("requisitos_v1.txt")).Replace("\r", ""));   // instalada con el .bat
        if (ok && !Funciona()) ok = Reparar();
        if (!ok || File.ReadAllText(done) != need) Componentes(need, done);
    }

    // ---------- Instalar y actualizar ----------
    static readonly string[] Sueltos = { "run.py", "requirements.txt", "README.md", "Extended Studio.bat", "repositorio.txt" };
    string recien;      // versión recién instalada: si no arranca, se vuelve a la anterior

    static Version Contenida(ZipArchive z, string root)
    {
        var e = z.GetEntry(root + "app/version.txt"); if (e == null) return null;
        using (var r = new StreamReader(e.Open())) return Lee(r.ReadToEnd());
    }

    void Instalar(ZipArchive zip, string root, Version v)
    {   // solo se cambia el programa; canciones, modelos y componentes no se tocan
        Decir("Instalando la versión " + v + "…");
        string old = Path.Combine(home, "version_anterior"), fresh = Path.Combine(home, "version_nueva");
        if (Directory.Exists(fresh)) Directory.Delete(fresh, true);
        foreach (var e in zip.Entries)
        {
            if (!e.FullName.StartsWith(root) || e.FullName.EndsWith("/")) continue;
            var n = e.FullName.Substring(root.Length);
            if (!n.StartsWith("app/") && !Sueltos.Contains(n) && n != Nombre.Exe) continue;
            var f = Path.GetFullPath(Path.Combine(fresh, n.Replace('/', '\\')));
            if (!f.StartsWith(fresh + "\\")) throw new Aviso("La versión descargada no es válida.");
            Directory.CreateDirectory(Path.GetDirectoryName(f)); e.ExtractToFile(f, true);
        }
        if (!EsApp(fresh) || !File.Exists(Path.Combine(fresh, "requirements.txt"))) throw new Aviso("La versión descargada está incompleta.");
        bool had = EsApp(home);
        if (Directory.Exists(old)) Directory.Delete(old, true);
        Directory.CreateDirectory(old);
        if (had)
        {
            foreach (var n in Sueltos) if (File.Exists(Path.Combine(home, n))) File.Copy(Path.Combine(home, n), Path.Combine(old, n));
            foreach (var n in new[] { "Actualizar.bat", "actualizar.ps1" }) if (File.Exists(Path.Combine(home, n))) File.Move(Path.Combine(home, n), Path.Combine(old, n));   // sustituidos por Actualizar()
            Directory.Move(Path.Combine(home, "app"), Path.Combine(old, "app"));
        }
        try
        {
            Directory.Move(Path.Combine(fresh, "app"), Path.Combine(home, "app"));
            foreach (var n in Sueltos)
            {
                var f = Path.Combine(fresh, n); if (!File.Exists(f)) continue;
                if (n == "repositorio.txt" && Repositorio(home) != null) continue;      // el que eligió el usuario
                File.Copy(f, Path.Combine(home, n), true);
            }
        }
        catch { if (had) Volver(); throw; }
        var exe = Path.Combine(fresh, Nombre.Exe);
        if (File.Exists(exe)) try { CambiarExe(exe); } catch (Exception e) { Anotar("El .exe no se ha cambiado: " + e.Message); }
        try { Directory.Delete(fresh, true); } catch (IOException) { }
        if (had) recien = v.ToString();
    }

    bool Mala(Version v) { var f = Path.Combine(home, "version_mala.txt"); return File.Exists(f) && File.ReadAllText(f).Trim() == v.ToString(); }

    void Volver()
    {
        string old = Path.Combine(home, "version_anterior"), app = Path.Combine(home, "app");
        if (!EsApp(old)) return;
        if (Directory.Exists(app)) Directory.Delete(app, true);
        Directory.Move(Path.Combine(old, "app"), app);
        foreach (var n in Sueltos) if (n != "repositorio.txt" && File.Exists(Path.Combine(old, n))) File.Copy(Path.Combine(old, n), Path.Combine(home, n), true);
        string mine = Path.Combine(home, Nombre.Exe), aside = Path.Combine(old, Nombre.Exe);
        if (File.Exists(aside)) try { File.Delete(mine); File.Move(aside, mine); } catch (Exception e) { Anotar("El .exe no se ha podido devolver: " + e.Message); }
    }

    void CambiarExe(string nuevo)
    {   // un .exe abierto no se puede sobrescribir, pero sí cambiar de nombre
        string mine = Path.Combine(home, Nombre.Exe), aside = Path.Combine(home, "version_anterior", Nombre.Exe);
        if (File.Exists(mine))
        {
            if (AssemblyName.GetAssemblyName(mine).Version >= AssemblyName.GetAssemblyName(nuevo).Version) return;
            Directory.CreateDirectory(Path.GetDirectoryName(aside));
            if (File.Exists(aside)) File.Delete(aside);
            File.Move(mine, aside);
        }
        File.Copy(nuevo, mine);
    }

    static string Repositorio(string d)
    {
        var f = Path.Combine(d, "repositorio.txt"); if (!File.Exists(f)) return null;
        return File.ReadAllLines(f).Select(l => l.Trim()).FirstOrDefault(l => Regex.IsMatch(l, @"^[\w.-]+/[\w.-]+$"));
    }

    static byte[] Bajar(string url, int ms, Action<double> avance = null)
    {
        var q = (HttpWebRequest)WebRequest.Create(url); q.Timeout = ms; q.ReadWriteTimeout = 30000; q.UserAgent = "ExtendedStudio";
        using (var r = q.GetResponse()) using (var s = r.GetResponseStream())
        {
            var m = new MemoryStream(); var b = new byte[65536]; int n;
            while ((n = s.Read(b, 0, b.Length)) > 0) { m.Write(b, 0, n); if (avance != null && r.ContentLength > 0) avance(m.Length / (double)r.ContentLength); }
            return m.ToArray();
        }
    }

    void Actualizar()
    {   // sin conexión o sin repositorio, el programa se abre igual
        var repo = Repositorio(home); if (repo == null) return;
        string test = Arg("--github");
        try
        {
            Decir("Buscando actualizaciones…");
            var text = Encoding.ASCII.GetString(Bajar((test ?? "https://raw.githubusercontent.com") + "/" + repo + "/HEAD/app/version.txt", 5000)).Trim();
            Version v; if (!Version.TryParse(text, out v) || v <= Instalada(home)) return;
            if (Mala(v)) { Anotar("La versión " + v + " no arrancó: se omite."); return; }
            Decir("Descargando la versión " + v + "…", "Tus canciones guardadas no se tocan.", 0.1);
            var data = Bajar((test ?? "https://github.com") + "/" + repo + "/archive/HEAD.zip", 20000);
            using (var zip = new ZipArchive(new MemoryStream(data)))
            {
                var e = zip.Entries.Where(x => x.FullName.EndsWith("/app/version.txt")).OrderBy(x => x.FullName.Length).FirstOrDefault();
                if (e == null) throw new Aviso("El repositorio no contiene el programa.");
                var root = e.FullName.Substring(0, e.FullName.Length - "app/version.txt".Length);
                if (Contenida(zip, root) > Instalada(home)) Instalar(zip, root, Contenida(zip, root));
            }
        }
        catch (Exception e) { Anotar("Actualización: " + e.Message); if (!EsApp(home)) Volver(); }
        finally { EnVentana(delegate { Barra(-1); hint.Text = ""; }); }
    }

    const string UvUrl = "https://files.pythonhosted.org/packages/bf/58/06a44d31faa6c149eb8ff52b5f8788a1a7ab49a99600d648c49c96d0f53d/uv-0.14.0-py3-none-win_amd64.whl";
    const string UvHuella = "bf2aa77b0798ddc74520593c4a89f37deca603761eec08a792587a934f42ecb3";
    string Herramienta()
    {   // uv instala Python y los componentes; se descarga solo cuando hace falta
        var uv = Path.Combine(home, "bin", "uv.exe"); if (File.Exists(uv)) return uv;
        Directory.CreateDirectory(Path.GetDirectoryName(uv));
        byte[] w;
        try { w = Bajar(UvUrl, 30000); } catch (WebException) { throw new Aviso("Hace falta conexión a internet para preparar la aplicación."); }
        using (var h = System.Security.Cryptography.SHA256.Create())
            if (BitConverter.ToString(h.ComputeHash(w)).Replace("-", "").ToLowerInvariant() != UvHuella) throw new Aviso("La descarga ha llegado dañada. Vuelve a intentarlo.");
        using (var z = new ZipArchive(new MemoryStream(w))) z.Entries.First(e => e.Name == "uv.exe").ExtractToFile(uv + ".parte", true);
        File.Move(uv + ".parte", uv); return uv;
    }

    bool Funciona()
    {
        try { using (var p = Lanzar(Path.Combine(home, ".venv", "Scripts", "python.exe"), "-c \"import fastapi,numpy\"", new string[0])) { p.WaitForExit(); return p.ExitCode == 0; } }
        catch (System.ComponentModel.Win32Exception) { return false; }
    }

    bool Reparar()
    {   // si se ha movido la carpeta o se ha quitado Python, se rehace el enlace sin volver a descargar los componentes
        Decir("Reparando la instalación…", "Un momento: la carpeta ha cambiado de sitio o falta Python.");
        try { Uv(Herramienta(), Path.Combine(home, "descargas"), "venv --allow-existing --python 3.13 --python-preference only-managed \"" + Path.Combine(home, ".venv") + "\""); }
        catch (Aviso) { return false; }
        return Funciona();
    }

    void ElegirPuerto()
    {
        var p = Arg("--puerto"); if (p != null) port = int.Parse(p);
        while (Escucha(port))
        {
            if (Pedir("/api/system") == null) { port++; continue; }       // otro programa usa ese puerto
            if (Preguntar(Nombre.Hoy + " ya está abierto en otra ventana (la negra del .bat).\n\nCiérrala y pulsa Reintentar.", MessageBoxButtons.RetryCancel) != DialogResult.Retry)
                throw new Aviso("Cierra la otra ventana de " + Nombre.Hoy + ".");
        }
    }

    void CopiarExe()
    {
        string me = Application.ExecutablePath, mine = Path.Combine(home, Nombre.Exe);
       if (!string.Equals(me, mine, StringComparison.OrdinalIgnoreCase))
        {
            if (File.Exists(mine) && AssemblyName.GetAssemblyName(mine).Version > Assembly.GetExecutingAssembly().GetName().Version) return;
            if (!File.Exists(mine) || AssemblyName.GetAssemblyName(mine).Version < Assembly.GetExecutingAssembly().GetName().Version) CambiarExe(me);
        }
        if (Arg("--carpeta") != null) return;
        foreach (var d in new[] { Environment.SpecialFolder.DesktopDirectory, Environment.SpecialFolder.Programs })
            try
            {
                string where = Arg("--base") ?? Environment.GetFolderPath(d), lnk = Path.Combine(where, Nombre.Hoy + ".lnk"), before = Path.Combine(where, Nombre.Antes + ".lnk");
                dynamic sh = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
                bool had = File.Exists(before) && string.Equals((string)sh.CreateShortcut(before).TargetPath, Path.Combine(home, Nombre.ExeAntes), StringComparison.OrdinalIgnoreCase);
                if (d == Environment.SpecialFolder.DesktopDirectory && File.Exists(Path.Combine(home, ".venv", "componentes.txt")) && !File.Exists(lnk) && !had) continue;   // lo borró el usuario
                dynamic s = sh.CreateShortcut(lnk);
                s.TargetPath = mine; s.WorkingDirectory = home; s.Save();
                if (had) File.Delete(before);       // el mismo icono, con el nombre nuevo
            }
            catch (Exception e) { Anotar("Acceso directo: " + e.Message); }
    }

    long esperado; double desde, hasta; string vigilar;
    void Componentes(string need, string done)
    {
        bool nvidia = File.Exists(Path.Combine(Environment.SystemDirectory, "nvidia-smi.exe"));
        long free = new DriveInfo(Path.GetPathRoot(home)).AvailableFreeSpace / 1000000000;
        if (free < (nvidia ? 14 : 7)) throw new Aviso("Hace falta más espacio en el disco: " + (nvidia ? 14 : 7) + " GB libres (hay " + free + ").");
        string venv = Path.Combine(home, ".venv"), cache = Path.Combine(home, "descargas");
        var note = "Solo ocurre la primera vez. Necesita internet y puede tardar entre 5 y 30 minutos según tu conexión." + (nvidia ? "" : "\nNo hay tarjeta NVIDIA: se instala la versión ligera.") + "\nSi la cierras, seguirá por donde iba al volver a abrirla.";
        Decir("Preparando la aplicación…", note, 0.01);
        var uv = Herramienta();
        if (File.Exists(Marca(home))) File.Delete(Marca(home));
        vigilar = cache;
        using (var tick = new System.Threading.Timer(delegate { Avance(); }, null, 1500, 1500))
        {
            Tramo(0.01, 0.05, 60);
            var py = Path.Combine(venv, "Scripts", "python.exe");
            Uv(uv, cache, "venv --clear --python 3.13 --python-preference only-managed \"" + venv + "\"");
            Decir("Descargando el motor de separación…", null, 0.05); Tramo(0.05, 0.75, nvidia ? 8000 : 1100);
            Uv(uv, cache, "pip install --python \"" + py + "\" torch==2.14.1 torchaudio==2.11.0 torchvision==0.29.1 --index-url https://download.pytorch.org/whl/" + (nvidia ? "cu126" : "cpu"));
            Decir("Descargando el resto de componentes…", null, 0.75); Tramo(0.75, 0.93, 1500);
            Uv(uv, cache, "pip install --python \"" + py + "\" -r \"" + Path.Combine(home, "requirements.txt") + "\"");
            vigilar = null;
            Decir("Comprobando que todo funciona…", null, 0.94);
            Correr(py, "-W ignore -c \"import imageio_ffmpeg,shutil;shutil.copy(imageio_ffmpeg.get_ffmpeg_exe(),'bin/ffmpeg.exe')\"");
            Correr(py, "-W ignore -c \"import torch,audio_separator,beat_this,fastapi,uvicorn,soundfile,soxr,scipy;print('GPU',torch.cuda.is_available())\"");
        }
        File.WriteAllText(done, need); File.WriteAllText(Marca(home), "ok");
        try { Directory.Delete(cache, true); } catch (IOException) { } catch (UnauthorizedAccessException) { }
        Decir("Abriendo…", "");
    }

    void Tramo(double a, double b, long mb) { desde = a; hasta = b; esperado = mb * 1000000 + (Directory.Exists(vigilar) ? Peso(vigilar) : 0); inicio = Directory.Exists(vigilar) ? Peso(vigilar) : 0; }
    long inicio;
    static long Peso(string d) { try { return new DirectoryInfo(d).EnumerateFiles("*", SearchOption.AllDirectories).Sum(f => { try { return f.Length; } catch (IOException) { return 0L; } }); } catch (IOException) { return 0; } catch (UnauthorizedAccessException) { return 0; } }
    int mirando;
    void Avance()
    {
        if (vigilar == null || Interlocked.Exchange(ref mirando, 1) == 1) return;
        try { double f = Math.Min(1, (Peso(vigilar) - inicio) / (double)Math.Max(1, esperado - inicio)); double p = desde + (hasta - desde) * f; EnVentana(delegate { if (track.Visible && p * track.Width > fill.Width) Barra(p); }); }
        finally { mirando = 0; }
    }

    void Uv(string uv, string cache, string a) { Correr(uv, a, "UV_CACHE_DIR", cache, "UV_PYTHON_INSTALL_DIR", Path.Combine(home, "python"), "UV_NO_CONFIG", "1", "UV_HTTP_TIMEOUT", "120", "UV_PYTHON_INSTALL_BIN", "0", "UV_PYTHON_INSTALL_REGISTRY", "0"); }

    Process Lanzar(string exe, string a, string[] env)
    {
        var i = new ProcessStartInfo(exe, a) { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true, WorkingDirectory = home, StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8 };
        i.EnvironmentVariables["PYTHONUTF8"] = "1"; i.EnvironmentVariables.Remove("PYTHONPATH"); i.EnvironmentVariables.Remove("PYTHONHOME");
        for (int k = 0; k + 1 < env.Length; k += 2) i.EnvironmentVariables[env[k]] = env[k + 1];
        var p = Process.Start(i);
        if (job == null) job = new Trabajo();
        job.Meter(p);       // si esta ventana desaparece, Windows cierra también lo que dejó en marcha
        DataReceivedEventHandler w = delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) Anotar("  " + e.Data); };
        p.OutputDataReceived += w; p.ErrorDataReceived += w; p.BeginOutputReadLine(); p.BeginErrorReadLine();
        return p;
    }
    void Correr(string exe, string a, params string[] env)
    {
        Anotar("> " + Path.GetFileName(exe) + " " + a);
        using (var p = Lanzar(exe, a, env)) { p.WaitForExit(); if (p.ExitCode != 0) throw new Aviso("No se ha podido completar la preparación. Comprueba tu conexión a internet."); }
    }

    // ---------- Servidor y ventana ----------
    static bool Escucha(int port) { using (var c = new TcpClient()) try { var r = c.BeginConnect("127.0.0.1", port, null, null); if (!r.AsyncWaitHandle.WaitOne(400)) return false; c.EndConnect(r); return true; } catch (SocketException) { return false; } }
    static int Numero(string json, string k) { var m = Regex.Match(json, "\"" + k + "\":\\s*(\\d+)"); return m.Success ? int.Parse(m.Groups[1].Value) : 0; }
    string Pedir(string path, string method = "GET")
    {
        try { var q = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + port + path); q.Method = method; if (method == "POST") q.ContentLength = 0; q.Timeout = method == "POST" ? 30000 : 6000; q.Proxy = null; using (var r = q.GetResponse()) using (var s = new StreamReader(r.GetResponseStream())) return s.ReadToEnd(); }
        catch (WebException) { return null; }
    }

    void Arrancar()
    {
        Decir("Abriendo…", "");
        server = Lanzar(Path.Combine(home, ".venv", "Scripts", "python.exe"), "-W ignore run.py --no-window", new[] { "PORT", port.ToString(), "EXTENDED_RAW", Arg("--github") ?? "https://raw.githubusercontent.com" });
        for (int i = 0; i < 600; i++)
        {
            if (server.HasExited) throw new Aviso("La aplicación se ha cerrado al arrancar.");
            if (Escucha(port)) return;
            Thread.Sleep(200);
        }
        throw new Aviso("La aplicación tarda demasiado en responder.");
    }

    async void Mostrar()
    {
        var url = "http://127.0.0.1:" + port + "/";
        try
        {
            var lib = Path.Combine(home, "bin"); File.WriteAllBytes(Path.Combine(lib, "WebView2Loader.dll"), Recursos.Leer("WebView2Loader.dll"));
            CoreWebView2Environment.SetLoaderDllFolderPath(lib);
            foreach (var d in new[] { "Cache", "Code Cache" }) try { Directory.Delete(Path.Combine(home, "ventana", "EBWebView", "Default", d), true); } catch (IOException) { } catch (UnauthorizedAccessException) { }
            var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(home, "ventana"));
            var w = new WebView2 { Dock = DockStyle.Fill, DefaultBackgroundColor = Fondo, Visible = false }; Controls.Add(w);
            await w.EnsureCoreWebView2Async(env);
            w.CoreWebView2.Settings.AreDevToolsEnabled = false; w.CoreWebView2.Settings.IsStatusBarEnabled = false; w.CoreWebView2.Settings.AreDefaultContextMenusEnabled = false;
            w.CoreWebView2.NavigationCompleted += delegate(object s, CoreWebView2NavigationCompletedEventArgs e)
            {
                Anotar("Ventana lista: " + e.IsSuccess); w.Visible = true; box.Visible = false; w.BringToFront(); w.Focus();
                if (args.Contains("--prueba")) Probar(w);
            };
            w.CoreWebView2.Navigate(url);
        }
        catch (Exception e)
        {   // sin WebView2: se abre en el navegador y esta ventana queda como interruptor
            Anotar(e.ToString()); Process.Start(url);
            step.Text = Nombre.Hoy + " está abierto en tu navegador."; hint.Text = "Deja esta ventana abierta mientras lo uses. Al cerrarla se cierra la aplicación.";
        }
        ready = true;
    }

    async void Probar(WebView2 w)
    {   // usado por las pruebas: guarda una captura de la ventana y se cierra
        await System.Threading.Tasks.Task.Delay(4000);
        using (var f = File.Create(Path.Combine(home, "captura.png"))) await w.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, f);
        Close();
    }

    void AlCerrar(object s, FormClosingEventArgs e)
    {
        if (ready && server != null && !server.HasExited && e.CloseReason != CloseReason.WindowsShutDown)     // si Windows se apaga, se limpia al volver a abrir
        {
            var b = Pedir("/api/busy") ?? ""; string t = null;
            if (Numero(b, "pending") > 0) t = "Todavía hay canciones procesándose. Si cierras ahora, se quedan a medias.";
            else if (Numero(b, "unsaved") > 0)
            {
                var names = Regex.Match(b, "\"names\":\\s*\\[(.*?)\\]").Groups[1].Value;
                t = "No has guardado ni descargado:\n\n" + string.Join("\n", Regex.Matches(names, "\"((?:[^\"\\\\]|\\\\.)*)\"").Cast<Match>().Select(x => "   " + Regex.Unescape(x.Groups[1].Value))) + "\n\nAl cerrar se borrará del programa. Tu canción original no se toca.";
            }
            if (t != null && MessageBox.Show(this, t + "\n\n¿Cerrar de todas formas?", Nombre.Hoy, MessageBoxButtons.YesNo, MessageBoxIcon.Warning) != DialogResult.Yes) { e.Cancel = true; return; }
            Text = Nombre.Hoy + ": cerrando…"; Pedir("/api/close", "POST");
        }
        closing = true;
        if (job != null) job.Cerrar();
    }
}

// Grupo de procesos que Windows cierra junto con esta ventana
class Trabajo
{
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern IntPtr CreateJobObject(IntPtr a, string n);
    [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr j, int c, IntPtr p, uint n);
    [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr j, IntPtr p);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
    IntPtr h = CreateJobObject(IntPtr.Zero, null);
    public Trabajo()
    {   // JOBOBJECT_EXTENDED_LIMIT_INFORMATION en 64 bits: 144 bytes, LimitFlags en el 16
        var p = Marshal.AllocHGlobal(144); for (int i = 0; i < 144; i++) Marshal.WriteByte(p, i, 0);
        Marshal.WriteInt32(p, 16, 0x2000); SetInformationJobObject(h, 9, p, 144); Marshal.FreeHGlobal(p);
    }
    public void Meter(Process p) { AssignProcessToJobObject(h, p.Handle); }
    public void Cerrar() { if (h != IntPtr.Zero) CloseHandle(h); h = IntPtr.Zero; }
}
