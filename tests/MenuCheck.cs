#:property TargetFramework=net10.0-windows
#:property PublishAot=false
#:property Nullable=disable
#:property AllowUnsafeBlocks=true

// Asks Windows for the real right-click menu of some files, prints it, and can click an item in it.
// It works on a hidden desktop, so neither the menu nor what it starts shows on the screen.
//
//   dotnet run tests/MenuCheck.cs -- LOG "Convert/MP3" FILE...     click it, wait for what it starts
//   dotnet run tests/MenuCheck.cs -- LOG "" FILE...                only list the menu
//
// The files must be in one folder. Run it from an ordinary terminal: the Claude app's own tools see
// a private copy of the registry.

using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;

static class MenuCheck
{
    const string Inside = "--inside";
    static StreamWriter log;

    static void Say(string s) { log.WriteLine(s); log.Flush(); }

    [STAThread]
    static int Main(string[] args)
    {
        if (args[0] != Inside) return Outside(args);
        log = new StreamWriter(args[1]);
        try { Run(args[2], args[3..]); Say("finished"); return 0; }
        catch (Exception e) { Say("EXCEPTION " + e); return 1; }
        finally { log.Close(); }
    }

    // --- Starting a copy of ourselves on the hidden desktop, and waiting for it and all it starts

    static int Outside(string[] args)
    {
        string name = "MenuCheck" + Guid.NewGuid().ToString("N")[..8];
        IntPtr desktop = CreateDesktop(name, 0, 0, 0, 0x10000000, 0);
        if (desktop == 0) throw new System.ComponentModel.Win32Exception();
        string line = $"\"{Environment.ProcessPath}\" {Inside} " + string.Join(" ", args.Select(a => $"\"{a}\""));
        var si = new StartupInfo { cb = Marshal.SizeOf<StartupInfo>(), desktop = "WinSta0\\" + name };
        if (!CreateProcess(null, new StringBuilder(line), 0, 0, false, 0x08000000, 0, null, ref si, out var pi))
            throw new System.ComponentModel.Win32Exception();
        if (WaitForSingleObject(pi.process, 60000) != 0) { TerminateProcess(pi.process, 99); Console.WriteLine("TIMED OUT"); }
        GetExitCodeProcess(pi.process, out int code);
        CloseDesktop(desktop);
        Console.WriteLine($"exit {code}, see {args[0]}");
        return code;
    }

    // --- The menu

    static void Run(string wanted, string[] files)
    {
        var pidls = new List<IntPtr>();
        IShellFolder folder = null;
        Guid folderId = typeof(IShellFolder).GUID, menuId = typeof(IContextMenu).GUID;
        foreach (string f in files)
        {
            Marshal.ThrowExceptionForHR(SHParseDisplayName(f, 0, out IntPtr full, 0, out _));
            Marshal.ThrowExceptionForHR(SHBindToParent(full, ref folderId, out object o, out IntPtr child));
            folder = (IShellFolder)o;
            pidls.Add(child);
        }
        Marshal.ThrowExceptionForHR(folder.GetUIObjectOf(0, pidls.Count, pidls.ToArray(), ref menuId, 0, out object m));
        var menu = (IContextMenu)m;
        IntPtr popup = CreatePopupMenu();
        Marshal.ThrowExceptionForHR(Math.Min(0, menu.QueryContextMenu(popup, 0, 1, 0x7FFF, 0)));

        int id = Walk(menu, popup, "", wanted, 0);
        if (wanted == "") return;
        if (id <= 0) throw new Exception($"No \"{wanted}\" in the menu.");
        Say($"clicking {wanted}");
        var invoke = new InvokeInfo { cb = Marshal.SizeOf<InvokeInfo>(), verb = id - 1, show = 1 };
        Marshal.ThrowExceptionForHR(menu.InvokeCommand(ref invoke));
        Watch();
    }

    /// Lists a menu, opening our own submenu the way Explorer does, and finds the item wanted.
    static int Walk(IContextMenu menu, IntPtr handle, string path, string wanted, int depth)
    {
        int found = 0;
        for (int i = 0; i < GetMenuItemCount(handle); i++)
        {
            var text = new StringBuilder(300);
            GetMenuString(handle, i, text, 300, 0x400);
            string name = text.ToString().Replace("&", "");
            IntPtr sub = GetSubMenu(handle, i);
            if (depth > 0 || name == "Convert")
                Say(new string(' ', depth * 4) + (name == "" ? "----" : name) + (sub != 0 ? "  >" : ""));
            string here = path + name;
            if (sub != 0 && name == "Convert")
            {
                if (menu is IContextMenu2 two) two.HandleMenuMsg(0x117, sub, i);  // WM_INITMENUPOPUP
                found = Math.Max(found, Walk(menu, sub, here + "/", wanted, depth + 1));
            }
            else if (sub == 0 && name != "" && here == wanted) found = GetMenuItemID(handle, i);
        }
        return found;
    }

    /// Pump messages until every copy of the converter has come and gone.
    static void Watch()
    {
        var clock = Stopwatch.StartNew();
        int most = 0;
        while (clock.Elapsed.TotalSeconds < 45)
        {
            while (PeekMessage(out var msg, 0, 0, 0, 1)) { TranslateMessage(ref msg); DispatchMessage(ref msg); }
            var mine = Process.GetProcessesByName("pythonw").Where(p =>
            {
                try { return p.StartTime > Process.GetCurrentProcess().StartTime; } catch { return false; }
            }).Count();
            most = Math.Max(most, mine);
            if (most > 0 && mine == 0) { Say($"up to {most} copies at once, all gone after {clock.Elapsed.TotalSeconds:F1} s"); return; }
            Thread.Sleep(20);
        }
        Say(most == 0 ? "nothing started" : "still running after 45 s");
    }

    // --- Windows

    [ComImport, Guid("000214E6-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IShellFolder
    {
        void ParseDisplayName(); void EnumObjects(); void BindToObject(); void BindToStorage();
        void CompareIDs(); void CreateViewObject(); void GetAttributesOf();
        [PreserveSig] int GetUIObjectOf(IntPtr owner, int count, [MarshalAs(UnmanagedType.LPArray)] IntPtr[] items, ref Guid id, IntPtr reserved, [MarshalAs(UnmanagedType.IUnknown)] out object result);
    }

    [ComImport, Guid("000214E4-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IContextMenu
    {
        [PreserveSig] int QueryContextMenu(IntPtr menu, int index, int first, int last, int flags);
        [PreserveSig] int InvokeCommand(ref InvokeInfo info);
        [PreserveSig] int GetCommandString(IntPtr id, int type, IntPtr reserved, IntPtr name, int max);
    }

    [ComImport, Guid("000214F4-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IContextMenu2
    {
        [PreserveSig] int QueryContextMenu(IntPtr menu, int index, int first, int last, int flags);
        [PreserveSig] int InvokeCommand(ref InvokeInfo info);
        [PreserveSig] int GetCommandString(IntPtr id, int type, IntPtr reserved, IntPtr name, int max);
        [PreserveSig] int HandleMenuMsg(int message, IntPtr w, IntPtr l);
    }

    [StructLayout(LayoutKind.Sequential)]
    struct InvokeInfo { public int cb, mask; public IntPtr hwnd, verb, parameters, directory; public int show, hotkey; public IntPtr icon; }
    [StructLayout(LayoutKind.Sequential)]
    struct Msg { public IntPtr hwnd; public int message; public IntPtr w, l; public int time, x, y; }
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct StartupInfo { public int cb; public string r, desktop, title; public int x, y, w, h, cx, cy, fill, flags; public short show, cb2; public IntPtr r2, i, o, e; }
    [StructLayout(LayoutKind.Sequential)]
    struct ProcessInfo { public IntPtr process, thread; public int pid, tid; }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)] static extern int SHParseDisplayName(string name, IntPtr bind, out IntPtr pidl, int wantedAttributes, out int attributes);
    [DllImport("shell32.dll")] static extern int SHBindToParent(IntPtr pidl, ref Guid id, [MarshalAs(UnmanagedType.IUnknown)] out object folder, out IntPtr child);
    [DllImport("user32.dll")] static extern IntPtr CreatePopupMenu();
    [DllImport("user32.dll")] static extern int GetMenuItemCount(IntPtr menu);
    [DllImport("user32.dll")] static extern int GetMenuItemID(IntPtr menu, int position);
    [DllImport("user32.dll")] static extern IntPtr GetSubMenu(IntPtr menu, int position);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetMenuString(IntPtr menu, int item, StringBuilder text, int max, int flags);
    [DllImport("user32.dll")] static extern bool PeekMessage(out Msg msg, IntPtr hwnd, int min, int max, int remove);
    [DllImport("user32.dll")] static extern bool TranslateMessage(ref Msg msg);
    [DllImport("user32.dll")] static extern IntPtr DispatchMessage(ref Msg msg);
    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern IntPtr CreateDesktop(string name, IntPtr device, IntPtr mode, int flags, uint access, IntPtr security);
    [DllImport("user32.dll")] static extern bool CloseDesktop(IntPtr desktop);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool CreateProcess(string app, StringBuilder line, IntPtr p, IntPtr t, bool inherit, int flags, IntPtr env, string dir, ref StartupInfo si, out ProcessInfo pi);
    [DllImport("kernel32.dll")] static extern int WaitForSingleObject(IntPtr handle, int ms);
    [DllImport("kernel32.dll")] static extern bool TerminateProcess(IntPtr handle, int code);
    [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr handle, out int code);
}
