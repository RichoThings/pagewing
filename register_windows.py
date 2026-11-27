#!/usr/bin/env python3
"""
Add Pagewing to Windows' "Open with" list for PDF files - for the current user only,
no admin rights needed. Your default PDF app is not changed.

    python register_windows.py            register (run again after moving the folder
                                          or reinstalling / upgrading Python)
    python register_windows.py --remove   undo everything this script added to Windows

What it does
  * makes Pagewing.ico from the app's logo
  * builds Pagewing.exe (compiled with the C# compiler that ships with Windows). It runs
    pagewing.py *inside its own process* by loading Python's engine DLL, so Windows -
    Task Manager, the taskbar, "Open with" - shows "Pagewing" with its icon, not Python.
    Pagewing.exe goes next to this script, or into the parent folder if a Pagewing.exe
    is already there (e.g. Pagewing.exe on top, everything else in an "Other" folder).
  * registers it under HKEY_CURRENT_USER: a "Pagewing.Document" file type, an entry in
    .pdf's "Open with" list, and Default-apps capabilities
"""
import ctypes
import io
import os
import subprocess
import sys
import tempfile
import winreg

HERE = os.path.dirname(os.path.abspath(__file__))
_PARENT = os.path.dirname(HERE)
EXE_DIR = _PARENT if os.path.exists(os.path.join(_PARENT, "Pagewing.exe")) else HERE
EXE = os.path.join(EXE_DIR, "Pagewing.exe")
ICO = os.path.join(HERE, "Pagewing.ico")
SCRIPT = os.path.join(HERE, "pagewing.py")
PROGID = "Pagewing.Document"
CAPS = r"Software\Pagewing\Capabilities"
DESC = "Fast, light PDF viewer"
HKCU = winreg.HKEY_CURRENT_USER
CSC = os.path.join(os.environ.get("WINDIR", r"C:\Windows"),
                   r"Microsoft.NET\Framework64\v4.0.30319\csc.exe")

LAUNCHER = r'''
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

[assembly: AssemblyTitle("Pagewing")]
[assembly: AssemblyProduct("Pagewing")]
[assembly: AssemblyDescription("Pagewing - fast, light PDF viewer")]
[assembly: AssemblyVersion("1.1.0.0")]
[assembly: AssemblyFileVersion("1.1.0.0")]

// Runs pagewing.py *inside* this process (Python's engine is loaded from its DLL), so
// Windows shows "Pagewing" and its icon instead of Python. Falls back to pythonw.exe.
static class PagewingLauncher
{
    const string PyHome = @"@PYHOME@";
    const string PyDll = @"@PYDLL@";
    const string PyW = @"@PYTHONW@";
    const string BuiltScript = @"@SCRIPT@";

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern IntPtr LoadLibraryExW(string path, IntPtr file, uint flags);
    [DllImport("kernel32.dll", CharSet = CharSet.Ansi, ExactSpelling = true)]
    static extern IntPtr GetProcAddress(IntPtr module, string name);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern int MessageBoxW(IntPtr hwnd, string text, string caption, uint type);

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    delegate int PyMainFn(int argc, IntPtr[] argv);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    delegate void PySetHomeFn(IntPtr home);

    static string FindScript(string dir)
    {
        foreach (string p in new string[] { Path.Combine(dir, "pagewing.py"),
                                            Path.Combine(dir, "Other", "pagewing.py"), BuiltScript })
            if (File.Exists(p)) return p;
        return null;
    }

    static int Main(string[] args)
    {
        string dir = AppDomain.CurrentDomain.BaseDirectory;
        string script = FindScript(dir);
        if (script == null)
        {
            MessageBoxW(IntPtr.Zero, "Pagewing could not find pagewing.py next to Pagewing.exe or in its " +
                        "'Other' folder.", "Pagewing", 0x10);
            return 1;
        }
        int rc = int.MinValue;
        // the window needs a single-threaded COM apartment (file dialogs); the OCR helper
        // needs a multi-threaded one (Windows' OCR engine)
        bool worker = args.Length > 0 && args[0] == "--ocr-worker";
        Thread t = new Thread(() => { rc = RunInProcess(script, args); }, 16 * 1024 * 1024);
        t.SetApartmentState(worker ? ApartmentState.MTA : ApartmentState.STA);
        t.Start();
        t.Join();
        return rc != int.MinValue ? rc : RunSeparate(script, args);
    }

    static int RunInProcess(string script, string[] args)
    {
        IntPtr dll = LoadLibraryExW(PyDll, IntPtr.Zero, 0x00000008);   // LOAD_WITH_ALTERED_SEARCH_PATH
        if (dll == IntPtr.Zero) return int.MinValue;
        IntPtr main = GetProcAddress(dll, "Py_Main");
        if (main == IntPtr.Zero) return int.MinValue;
        IntPtr setHome = GetProcAddress(dll, "Py_SetPythonHome");
        if (setHome != IntPtr.Zero)
            ((PySetHomeFn)Marshal.GetDelegateForFunctionPointer(setHome, typeof(PySetHomeFn)))(
                Marshal.StringToHGlobalUni(PyHome));
        else
            Environment.SetEnvironmentVariable("PYTHONHOME", PyHome);
        string exe = Process.GetCurrentProcess().MainModule.FileName;
        IntPtr[] argv = new IntPtr[args.Length + 2];
        argv[0] = Marshal.StringToHGlobalUni(exe);
        argv[1] = Marshal.StringToHGlobalUni(script);
        for (int i = 0; i < args.Length; i++) argv[i + 2] = Marshal.StringToHGlobalUni(args[i]);
        PyMainFn pyMain = (PyMainFn)Marshal.GetDelegateForFunctionPointer(main, typeof(PyMainFn));
        return pyMain(argv.Length, argv);
    }

    static int RunSeparate(string script, string[] args)
    {
        string python = PyW, prefix = "";
        if (!File.Exists(python))
        {
            string pyw = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "pyw.exe");
            if (File.Exists(pyw)) { python = pyw; prefix = "-3 "; }
            else python = "pythonw.exe";
        }
        StringBuilder sb = new StringBuilder(prefix);
        sb.Append('"').Append(script).Append('"');
        foreach (string a in args) sb.Append(" \"").Append(a.Replace("\"", "")).Append('"');
        try
        {
            ProcessStartInfo psi = new ProcessStartInfo(python, sb.ToString());
            psi.UseShellExecute = false;
            psi.WorkingDirectory = Path.GetDirectoryName(script);
            Process.Start(psi);
            return 0;
        }
        catch (Exception e)
        {
            MessageBoxW(IntPtr.Zero, "Pagewing could not start Python:\n" + e.Message, "Pagewing", 0x10);
            return 1;
        }
    }
}
'''


def make_icon():
    """Pagewing.ico with a separately drawn image for every size (simplified art when small)."""
    sys.path.insert(0, HERE)
    import pagewing
    from PIL import Image
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    imgs = {s: Image.open(io.BytesIO(pagewing.logo_png(s))).convert("RGBA") for s in sizes}
    imgs[256].save(ICO, format="ICO", sizes=[(s, s) for s in sizes],
                   append_images=[imgs[s] for s in sizes if s != 256])


def make_launcher():
    if not os.path.exists(CSC):
        sys.exit("The C# compiler that ships with Windows (.NET Framework 4) was not found.")
    home = sys.base_prefix
    pydll = os.path.join(home, "python%d%d.dll" % sys.version_info[:2])
    pythonw = os.path.join(home, "pythonw.exe")
    src_code = (LAUNCHER.replace("@PYHOME@", home).replace("@PYDLL@", pydll)
                .replace("@PYTHONW@", pythonw).replace("@SCRIPT@", SCRIPT))
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "Pagewing.cs")
        with open(src, "w", encoding="utf-8") as f:
            f.write(src_code)
        r = subprocess.run([CSC, "/nologo", "/target:winexe", "/optimize+", f"/out:{EXE}",
                            f"/win32icon:{ICO}", src], capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit("Building Pagewing.exe failed:\n" + r.stdout + r.stderr)


def put(path, name, value, kind=winreg.REG_SZ):
    with winreg.CreateKeyEx(HKCU, path, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, name, 0, kind, value)


def delete_tree(path):
    try:
        with winreg.OpenKey(HKCU, path, 0, winreg.KEY_ALL_ACCESS) as k:
            while True:
                try:
                    sub = winreg.EnumKey(k, 0)
                except OSError:
                    break
                delete_tree(path + "\\" + sub)
        winreg.DeleteKey(HKCU, path)
    except FileNotFoundError:
        pass


def delete_value(path, name):
    try:
        with winreg.OpenKey(HKCU, path, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, name)
    except FileNotFoundError:
        pass


def notify_shell():
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)   # SHCNE_ASSOCCHANGED


def register():
    make_icon()
    make_launcher()
    cmd = f'"{EXE}" "%1"'
    icon = f"{EXE},0"
    base = rf"Software\Classes\{PROGID}"
    put(base, "", "PDF Document")
    put(base + r"\DefaultIcon", "", icon)
    put(base + r"\shell\open\command", "", cmd)
    put(base + r"\Application", "ApplicationName", "Pagewing")
    put(base + r"\Application", "ApplicationIcon", icon)
    put(base + r"\Application", "ApplicationDescription", DESC)
    put(r"Software\Classes\.pdf\OpenWithProgids", PROGID, b"", winreg.REG_NONE)
    app = r"Software\Classes\Applications\Pagewing.exe"
    put(app, "FriendlyAppName", "Pagewing")
    put(app + r"\DefaultIcon", "", icon)
    put(app + r"\shell\open\command", "", cmd)
    put(app + r"\SupportedTypes", ".pdf", "")
    put(CAPS, "ApplicationName", "Pagewing")
    put(CAPS, "ApplicationDescription", DESC)
    put(CAPS, "ApplicationIcon", icon)
    put(CAPS + r"\FileAssociations", ".pdf", PROGID)
    put(r"Software\RegisteredApplications", "Pagewing", CAPS)
    notify_shell()
    print(f"Pagewing is registered ({EXE}). Right-click a PDF > Open with > Pagewing.")


def remove():
    delete_tree(rf"Software\Classes\{PROGID}")
    delete_tree(r"Software\Classes\Applications\Pagewing.exe")
    delete_tree(r"Software\Pagewing")
    delete_value(r"Software\Classes\.pdf\OpenWithProgids", PROGID)
    delete_value(r"Software\RegisteredApplications", "Pagewing")
    notify_shell()
    print("Pagewing was removed from Windows' Open with list. "
          "(Pagewing.exe and Pagewing.ico are left in place; delete them if you like.)")


if __name__ == "__main__":
    if sys.platform != "win32":
        sys.exit("This script is for Windows.")
    remove() if "--remove" in sys.argv[1:] else register()
