// FlowZapService.cs — фоновая служба FlowZap.
//
// Зачем: winws.exe (WinDivert) и DNS требуют прав администратора. Служба
// ставится один раз (одно окно UAC), работает от LocalSystem и выполняет
// только узкий набор команд от FlowZap, который сам запускается без прав
// администратора: запустить/остановить winws, включить/сбросить DNS,
// обновить свой winws до нужной версии zapret (сама, с GitHub — без UAC).
//
// Связь — именованный канал \\.\pipe\flowzap-service: сообщения
// «4 байта длины (LE) + JSON в UTF-8». Доступ к каналу — только у
// пользователей, вошедших в Windows на этом компьютере (не по сети).
//
// Безопасность:
//   * служба запускает только свой winws.exe или winws2.exe из Program Files
//     (пользователи её только читают); произвольные программы — нет;
//   * файлы (списки, .bin) клиент присылает содержимым — служба не открывает
//     пути, указанные клиентом, и пишет их только в свою папку run\;
//   * аргументы winws проверяются по устройству, а не по списку имён (новые
//     параметры из новых версий zapret проходят без обновления службы):
//     «--имя[=значение]», значение — только из букв, цифр и . _ , : = + ! -
//     (без путей, кавычек, @ и знаков, которые winws или cygwin могли бы
//     развернуть в путь). Для Zapret 2 разрешены только параметры штатных
//     пресетов, Lua-файлы своей копии и действия из проверенного архива;
//   * свой winws служба обновляет только сама: скачивает релиз Flowseal с
//     GitHub (или зеркала SourceForge) и сверяет sha256 из GitHub API; от
//     клиента — лишь номер версии, файлов от него служба не берёт;
//   * DNS — только IP-адреса (проверяются как IP); ставятся через Windows
//     API, запасной путь — свой скрипт PowerShell, от клиента в него
//     попадают лишь адреса;
//   * обновление самого FlowZap (замена FlowZap.exe и _internal после его
//     закрытия, перезапуск) служба делает от имени попросившего
//     пользователя — с его правами, не с правами системы (см. AppUpdate);
//   * winws в job-объекте: падение службы гасит и его; отключение FlowZap,
//     запустившего обход, — тоже. DNS, включённый FlowZap, при его
//     отключении (закрыли, упал) сбрасывается на автоматический.
//
// Собирается встроенным в Windows компилятором .NET Framework 4 (C# 5):
// service/build.py. Поэтому без синтаксиса новее C# 5.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.ServiceProcess;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;

[assembly: AssemblyTitle("FlowZap Service")]
[assembly: AssemblyDescription("Фоновая служба FlowZap: запуск обхода и системные настройки")]
[assembly: AssemblyProduct("FlowZap")]
[assembly: AssemblyVersion("1.5.5.0")]
[assembly: AssemblyFileVersion("1.5.5.0")]

namespace FlowZap.Service
{
    static class Const
    {
        public const string ServiceName = "FlowZapService";
        public const string DisplayName = "FlowZap Service";
        public const string Version = "1.5.5";
        public const int Protocol = 1;
        // Файлы пресета (списки, .bin) — сейчас около 2 МБ; сообщение — они в base64
        public const int MaxRequestBytes = 16 * 1024 * 1024;
        public const int MaxMessageBytes = 24 * 1024 * 1024;
        public const int MaxClients = 16;
        public const int MaxLines = 300;
        public const string ReadyMark = "capture is started";
        public static readonly string[] EngineFiles = { "winws.exe", "cygwin1.dll", "WinDivert.dll", "WinDivert64.sys" };
        public const string Zapret2Tag = "2.0.0";
        public static readonly string[] Engine2Lua = {
            "blobs.lua", "zapret-lib.lua", "zapret-antidpi.lua", "quic-upgrade.lua",
            "wssize-compensate.lua", "wssize-retry.lua"
        };
        public static readonly string[] Engine2Bin = { "winws2.exe", "cygwin1.dll", "WinDivert.dll", "WinDivert64.sys" };
        public static bool IsZapret2(string tag)
        {
            return string.Equals(tag.TrimStart('v', 'V'), Zapret2Tag, StringComparison.Ordinal);
        }
        // Для --console (разработка): своя папка и своё имя канала
        public static string PipeName = "flowzap-service";
        public static bool ConsoleMode;
    }

    static class Paths
    {
        public static string Root;

        public static string DefaultRoot()
        {
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "FlowZap", "Service");
        }

        public static string Engine { get { return Path.Combine(Root, "engine"); } }
        public static string Run { get { return Path.Combine(Root, "run"); } }
        public static string Logs { get { return Path.Combine(Root, "logs"); } }
        public static string Exe { get { return Path.Combine(Root, "FlowZapService.exe"); } }
    }

    static class Log
    {
        static readonly object Gate = new object();

        public static void Write(string message)
        {
            Append("service.log", message);
        }

        public static void Append(string fileName, string message)
        {
            try
            {
                lock (Gate)
                {
                    Directory.CreateDirectory(Paths.Logs);
                    string file = Path.Combine(Paths.Logs, fileName);
                    FileInfo info = new FileInfo(file);
                    if (info.Exists && info.Length > 512 * 1024)
                    {
                        string old = file + ".1";
                        if (File.Exists(old)) File.Delete(old);
                        File.Move(file, old);
                    }
                    File.AppendAllText(file, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " " + message + Environment.NewLine, Encoding.UTF8);
                }
            }
            catch (Exception)
            {
                // лог не должен ронять службу
            }
        }
    }

    static class Native
    {
        [StructLayout(LayoutKind.Sequential)]
        public struct IO_COUNTERS
        {
            public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
            public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct JOBOBJECT_BASIC_LIMIT_INFORMATION
        {
            public long PerProcessUserTimeLimit;
            public long PerJobUserTimeLimit;
            public uint LimitFlags;
            public UIntPtr MinimumWorkingSetSize;
            public UIntPtr MaximumWorkingSetSize;
            public uint ActiveProcessLimit;
            public UIntPtr Affinity;
            public uint PriorityClass;
            public uint SchedulingClass;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        {
            public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
            public IO_COUNTERS IoInfo;
            public UIntPtr ProcessMemoryLimit;
            public UIntPtr JobMemoryLimit;
            public UIntPtr PeakProcessMemoryUsed;
            public UIntPtr PeakJobMemoryUsed;
        }

        public const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000;
        public const int JobObjectExtendedLimitInformation = 9;
        public const int MOVEFILE_DELAY_UNTIL_REBOOT = 0x4;

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        public static extern IntPtr CreateJobObject(IntPtr attributes, string name);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref JOBOBJECT_EXTENDED_LIMIT_INFORMATION info, uint size);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool CloseHandle(IntPtr handle);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool GetNamedPipeClientProcessId(IntPtr pipe, out uint processId);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        public static extern bool MoveFileEx(string existing, string replacement, int flags);

        [DllImport("kernel32.dll")]
        public static extern uint SetErrorMode(uint mode);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        public static extern uint GetFinalPathNameByHandle(SafeFileHandle file, StringBuilder path, uint size, uint flags);

        public const uint SEM_FAILCRITICALERRORS = 0x0001, SEM_NOGPFAULTERRORBOX = 0x0002, SEM_NOOPENFILEERRORBOX = 0x8000;

        // ── запуск программы от имени пользователя (обновление FlowZap) ──

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        public struct STARTUPINFO
        {
            public int cb;
            public string lpReserved, lpDesktop, lpTitle;
            public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
            public short wShowWindow, cbReserved2;
            public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct PROCESS_INFORMATION
        {
            public IntPtr hProcess, hThread;
            public int dwProcessId, dwThreadId;
        }

        public const uint TOKEN_ALL_ACCESS = 0xF01FF;
        public const int SecurityImpersonation = 2, TokenPrimary = 1;
        public const uint CREATE_UNICODE_ENVIRONMENT = 0x400;
        public const int ERROR_PRIVILEGE_NOT_HELD = 1314;

        [DllImport("advapi32.dll", SetLastError = true)]
        public static extern bool DuplicateTokenEx(IntPtr token, uint access, IntPtr attributes, int level, int type, out IntPtr newToken);

        [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        public static extern bool CreateProcessAsUser(IntPtr token, string application, StringBuilder commandLine,
            IntPtr processAttributes, IntPtr threadAttributes, bool inheritHandles, uint flags, IntPtr environment,
            string currentDirectory, ref STARTUPINFO startup, out PROCESS_INFORMATION info);

        [DllImport("userenv.dll", SetLastError = true)]
        public static extern bool CreateEnvironmentBlock(out IntPtr environment, IntPtr token, bool inherit);

        [DllImport("userenv.dll", SetLastError = true)]
        public static extern bool DestroyEnvironmentBlock(IntPtr environment);

        // Аргумент командной строки по правилам Windows (CommandLineToArgvW)
        public static string Quote(string arg)
        {
            if (arg.Length > 0 && arg.IndexOfAny(new[] { ' ', '\t', '"' }) < 0) return arg;
            StringBuilder sb = new StringBuilder("\"");
            int slashes = 0;
            foreach (char c in arg)
            {
                if (c == '\\') { slashes++; continue; }
                if (c == '"') { sb.Append('\\', slashes * 2 + 1); sb.Append('"'); slashes = 0; continue; }
                sb.Append('\\', slashes); slashes = 0; sb.Append(c);
            }
            sb.Append('\\', slashes * 2);
            sb.Append('"');
            return sb.ToString();
        }
    }

    // ── Проверка запроса на запуск winws ─────────────────────────────────

    sealed class StartPlan
    {
        public List<object> Args = new List<object>();          // string (готовый аргумент) или FileArg
        public List<KeyValuePair<string, byte[]>> Files = new List<KeyValuePair<string, byte[]>>();
    }

    sealed class FileArg
    {
        public string Option;
        public string Prefix;
        public int Index;
    }

    static class Validation
    {
        static readonly Regex OptionName = new Regex(@"\A--[a-z0-9][a-z0-9-]{0,63}\z");
        static readonly Regex FilePrefix = new Regex(@"\A(\+[0-9]{1,6})?@?\z");
        // Путь с диском (C:x, @D:\x, ,E:y) — в любом месте значения
        static readonly Regex DrivePath = new Regex(@"(\A|[@,=+:])[A-Za-z]:(?!:)");
        static readonly Regex SafeName = new Regex(@"[^A-Za-z0-9._-]");
        static readonly Regex ValueChars = new Regex(@"\A[A-Za-z0-9._,:=+!-]*\z");
        // Отладка winws пишет в вывод адреса и сайты всего трафика компьютера,
        // а вывод служба отдаёт любому клиенту канала. FlowZap её не использует
        static readonly HashSet<string> Forbidden = new HashSet<string> { "--debug", "--lua-init" };
        static readonly HashSet<string> Engine2Options = new HashSet<string> {
            "--blob", "--filter-l7", "--filter-tcp", "--filter-udp", "--hostlist",
            "--hostlist-domains", "--hostlist-exclude", "--hostlist-exclude-domains",
            "--import", "--in-range", "--ipcache-hostname", "--ipcache-lifetime", "--ipset",
            "--ipset-exclude", "--lua-desync", "--name", "--new", "--out-range",
            "--payload", "--template", "--wf-tcp-empty", "--wf-tcp-out", "--wf-udp-out"
        };
        static readonly HashSet<string> Engine2FileOptions = new HashSet<string> {
            "--hostlist", "--hostlist-exclude", "--ipset", "--ipset-exclude"
        };
        static readonly string InlineZero = "zero256=string.rep(string.char(0),256)";

        static string CheckEngine2Arg(string text, HashSet<string> actions)
        {
            int eq = text.IndexOf('=');
            string option = eq < 0 ? text : text.Substring(0, eq);
            string value = eq < 0 ? "" : text.Substring(eq + 1);
            if (option == "--lua-init")
            {
                if (value == InlineZero) return "--lua-init=" + InlineZero;
                foreach (string file in Const.Engine2Lua)
                    if (value == file)
                        return "--lua-init=@" + Path.Combine(Paths.Engine, "lua", file);
                throw new ArgumentException("Неподдерживаемый Lua-файл Zapret 2");
            }
            if (!Engine2Options.Contains(option) || Engine2FileOptions.Contains(option))
                throw new ArgumentException("Недопустимый параметр Zapret 2: " + Cut(option));
            if (option == "--lua-desync" && !actions.Contains(value))
                throw new ArgumentException("Действие Lua отсутствует в проверенных пресетах Zapret 2");
            if (option == "--name" && value.Length <= 80 && Regex.IsMatch(value, @"\A[A-Za-z0-9 ._-]+\z"))
                return text;
            return CheckArg(text);
        }

        public static StartPlan Parse(Dictionary<string, object> request, HashSet<string> engine2Actions = null)
        {
            StartPlan plan = new StartPlan();
            object[] files = request.ContainsKey("files") ? request["files"] as object[] : new object[0];
            object[] args = request.ContainsKey("args") ? request["args"] as object[] : null;
            if (files == null || args == null) throw new ArgumentException("Некорректный запрос на запуск");
            if (args.Length == 0 || args.Length > 2000) throw new ArgumentException("Некорректное число аргументов");

            long total = 0;
            for (int i = 0; i < files.Length; i++)
            {
                Dictionary<string, object> f = files[i] as Dictionary<string, object>;
                if (f == null || !(f.ContainsKey("name") && f["name"] is string) || !(f.ContainsKey("data") && f["data"] is string))
                    throw new ArgumentException("Некорректный файл в запросе");
                byte[] data = Convert.FromBase64String((string)f["data"]);
                total += data.Length;
                if (total > Const.MaxRequestBytes) throw new ArgumentException("Слишком большие файлы пресета");
                string name = SafeName.Replace(Path.GetFileName((string)f["name"]), "_");
                if (name.Length == 0 || name.Length > 100) name = "file";
                plan.Files.Add(new KeyValuePair<string, byte[]>("f" + i + "_" + name, data));
            }

            foreach (object item in args)
            {
                string text = item as string;
                if (text != null)
                {
                    plan.Args.Add(engine2Actions == null ? CheckArg(text) : CheckEngine2Arg(text, engine2Actions));
                    continue;
                }
                Dictionary<string, object> fa = item as Dictionary<string, object>;
                if (fa == null || !(fa.ContainsKey("opt") && fa["opt"] is string) || !fa.ContainsKey("file"))
                    throw new ArgumentException("Некорректный аргумент в запросе");
                string option = (string)fa["opt"];
                string prefix = fa.ContainsKey("prefix") && fa["prefix"] is string ? (string)fa["prefix"] : "";
                int index = Convert.ToInt32(fa["file"]);
                if (!OptionName.IsMatch(option) || Forbidden.Contains(option)) throw new ArgumentException("Недопустимый параметр: " + Cut(option));
                if (engine2Actions != null && (!Engine2FileOptions.Contains(option) || prefix.Length != 0))
                    throw new ArgumentException("Недопустимый файл Zapret 2: " + Cut(option));
                if (!FilePrefix.IsMatch(prefix)) throw new ArgumentException("Недопустимый параметр: " + Cut(option));
                if (index < 0 || index >= plan.Files.Count) throw new ArgumentException("Нет файла для " + option);
                FileArg arg = new FileArg();
                arg.Option = option; arg.Prefix = prefix; arg.Index = index;
                plan.Args.Add(arg);
            }
            return plan;
        }

        static string CheckArg(string arg)
        {
            if (arg.Length > 8192) throw new ArgumentException("Слишком длинный параметр");
            int eq = arg.IndexOf('=');
            string name = eq < 0 ? arg : arg.Substring(0, eq);
            string value = eq < 0 ? "" : arg.Substring(eq + 1);
            if (!OptionName.IsMatch(name) || Forbidden.Contains(name) || !SafeValue(value))
                throw new ArgumentException("Недопустимый параметр: " + Cut(arg));
            return arg;
        }

        // Значение без путей: файлы приходят только содержимым (см. FileArg).
        // Разрешённые символы, а не запрещённые: cygwin в winws сам разбирает
        // командную строку (кавычки, шаблоны), поэтому любой «необычный» знак
        // может стать путём уже после проверки.
        static bool SafeValue(string value)
        {
            return ValueChars.IsMatch(value) && !value.Contains("..") && !DrivePath.IsMatch(value);
        }

        static string Cut(string s)
        {
            return s.Length > 80 ? s.Substring(0, 80) + "…" : s;
        }
    }

    // ── winws ─────────────────────────────────────────────────────────────

    // Под gate движка. Запоминаем только то, что меняли сами.
    sealed class TcpTimestamps
    {
        readonly Func<string, string> run;
        string original;

        public TcpTimestamps() : this(Netsh) { }
        internal TcpTimestamps(Func<string, string> command) { run = command; }

        static string Netsh(string command)
        {
            var psi = new ProcessStartInfo(
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "netsh.exe"),
                "interface tcp " + command);
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            using (Process p = Process.Start(psi))
            {
                Task<string> output = p.StandardOutput.ReadToEndAsync();
                if (!p.WaitForExit(5000))
                {
                    p.Kill();
                    throw new System.TimeoutException("netsh не ответил вовремя");
                }
                if (p.ExitCode != 0 || !output.Wait(1000))
                    throw new InvalidOperationException("Ошибка netsh: " + command);
                return output.Result;
            }
        }

        string Read()
        {
            Match match = Regex.Match(run("dump"), @"(?im)^\s*set\s+global\s+[^\r\n]*?\btimestamps=(enabled|disabled|allowed|default)(?=\s|$)");
            if (!match.Success) throw new InvalidOperationException("Не удалось прочитать TCP Timestamps");
            return match.Groups[1].Value.ToLowerInvariant();
        }

        public void Enable()
        {
            try
            {
                string current = Read();
                if (current == "enabled") return;
                original = current;
                run("set global timestamps=enabled");
            }
            catch (Exception e) { Log.Write("Включение TCP Timestamps: " + e.Message); }
        }

        public void Restore()
        {
            if (original == null) return;
            try
            {
                // Учитываем ручное изменение во время работы FlowZap.
                if (Read() == "enabled") run("set global timestamps=" + original);
                original = null;
            }
            catch (Exception e) { Log.Write("Восстановление TCP Timestamps: " + e.Message); }
        }
    }

    sealed class Engine
    {
        readonly object gate = new object();
        Process process;
        IntPtr job = IntPtr.Zero;
        bool exited;
        bool ready;
        object exitCode;            // int или null (остановлен по запросу / не запускался)
        int ownerClient;            // кто запустил: его отключение гасит обход
        readonly TcpTimestamps timestamps = new TcpTimestamps();
        string engineVersion;       // version.txt движка; null — прочитать заново
        long seq;
        readonly LinkedList<KeyValuePair<long, string>> lines = new LinkedList<KeyValuePair<long, string>>();

        public Engine()
        {
            try { RecoverEngine(); }
            catch (Exception e)
            {
                // DNS остаётся доступен даже при отказе восстановления winws.
                // Новая замена повторит восстановление и не удалит резервную копию.
                Log.Write("Не удалось восстановить движок после прерывания обновления: " + e);
            }
        }

        public static string EngineFile(string name) { return Path.Combine(Paths.Engine, name); }

        static bool CompleteEngine(string directory)
        {
            if (!Directory.Exists(directory)) return false;
            string version = Path.Combine(directory, "version.txt");
            if (!File.Exists(version)) return false;
            string tag = File.ReadAllText(version).Trim();
            if (tag.Length == 0) return false;
            bool modern = Const.IsZapret2(tag);
            foreach (string file in modern ? Const.Engine2Bin : Const.EngineFiles)
                if (!NonemptyFile(Path.Combine(directory, file))) return false;
            if (modern)
            {
                foreach (string file in Const.Engine2Lua)
                    if (!NonemptyFile(Path.Combine(directory, "lua", file))) return false;
                if (!NonemptyFile(Path.Combine(directory, "lua-actions.txt"))) return false;
            }
            return true;
        }

        static bool NonemptyFile(string path)
        {
            return File.Exists(path) && new FileInfo(path).Length > 0;
        }

        static void RecoverEngine()
        {
            string old = Paths.Engine + ".old";
            if (!Directory.Exists(old)) return;
            Installer.CheckNoReparse(Paths.Engine);
            Installer.CheckNoReparse(old);
            // Вся новая папка переносится одним переименованием. Если она
            // полная, замена закончилась; .old мог остаться из-за отказа уборки.
            if (CompleteEngine(Paths.Engine)) return;
            if (!CompleteEngine(old))
                throw new InvalidOperationException("Резервная копия движка неполная — файлы сохранены");
            string rejected = null;
            if (Directory.Exists(Paths.Engine))
            {
                rejected = Paths.Engine + ".incomplete-" + Guid.NewGuid().ToString("N");
                MoveDirWithRetry(Paths.Engine, rejected);
            }
            try { MoveDirWithRetry(old, Paths.Engine); }
            catch
            {
                if (rejected != null && !Directory.Exists(Paths.Engine))
                    MoveDirWithRetry(rejected, Paths.Engine);
                throw;
            }
            Log.Write("После прерывания обновления восстановлен прежний движок zapret");
        }

        // Поставить новые файлы движка (папка newDir уже проверена и заполнена):
        // остановить winws и драйвер WinDivert, поменять папки местами, при
        // сбое — вернуть старую.
        public void ReplaceEngine(string newDir)
        {
            lock (gate)
            {
                RecoverEngine();
                if (!CompleteEngine(newDir))
                    throw new InvalidOperationException("Новая версия движка неполная — обновление отменено");
                engineVersion = null;
                StopLocked();
                KillStrays();
                Installer.TrySc("stop", "WinDivert");
                Installer.TrySc("stop", "WinDivert14");
                string old = Paths.Engine + ".old";
                Installer.CheckNoReparse(old);
                // Отказ уборки не должен назначать удаление этого пути при
                // перезагрузке: здесь скоро будет новая резервная копия.
                if (Directory.Exists(old)) Directory.Delete(old, true);
                bool hadOld = Directory.Exists(Paths.Engine);
                if (hadOld) MoveDirWithRetry(Paths.Engine, old);
                try { MoveDirWithRetry(newDir, Paths.Engine); }
                catch (Exception)
                {
                    if (hadOld) MoveDirWithRetry(old, Paths.Engine);
                    throw;
                }
                // Оставляем проверенный прежний комплект для отката после пробного запуска.
                AddLine("[служба] winws обновлён до zapret " + ReadEngineVersion());
            }
        }

        public Dictionary<string, object> RollbackEngine(string expected, string previous)
        {
            lock (gate)
            {
                RecoverEngine();
                string old = Paths.Engine + ".old";
                Installer.CheckNoReparse(old);
                string current = ReadEngineVersion();
                if (current == previous && CompleteEngine(Paths.Engine))
                    return new Dictionary<string, object> { { "ok", true }, { "engine_version", current } };
                if (current != expected || !CompleteEngine(old) ||
                    File.ReadAllText(Path.Combine(old, "version.txt")).Trim() != previous)
                    throw new InvalidOperationException("Резервная версия движка не совпадает с запросом");
                StopLocked();
                KillStrays();
                Installer.TrySc("stop", "WinDivert");
                Installer.TrySc("stop", "WinDivert14");
                string rejected = Paths.Engine + ".rejected-" + Guid.NewGuid().ToString("N");
                MoveDirWithRetry(Paths.Engine, rejected);
                try { MoveDirWithRetry(old, Paths.Engine); }
                catch
                {
                    if (!Directory.Exists(Paths.Engine)) MoveDirWithRetry(rejected, Paths.Engine);
                    throw;
                }
                engineVersion = null;
                try { Directory.Delete(rejected, true); }
                catch (Exception e) { Log.Write("Не удалось удалить отклонённый комплект: " + e.Message); }
                return new Dictionary<string, object> { { "ok", true }, { "engine_version", previous } };
            }
        }

        static void MoveDirWithRetry(string from, string to)
        {
            for (int i = 0; ; i++)
            {
                try { Directory.Move(from, to); return; }
                catch (IOException)
                {
                    if (i >= 20) throw;
                    Thread.Sleep(300);
                }
            }
        }

        public Dictionary<string, object> Start(Dictionary<string, object> request, int client)
        {
            lock (gate)
            {
                bool modern = Const.IsZapret2(ReadEngineVersion());
                bool requestedModern = request.ContainsKey("engine") && (request["engine"] as string) == "winws2";
                if (modern != requestedModern)
                    throw new InvalidOperationException("Поколение установленного движка не совпадает с пресетом");
                foreach (string f in modern ? Const.Engine2Bin : Const.EngineFiles)
                    if (!File.Exists(EngineFile(f)))
                        throw new InvalidOperationException("В службе нет " + f + " — переустановите службу в настройках FlowZap");
                HashSet<string> actions = modern ? new HashSet<string>(File.ReadAllLines(EngineFile("lua-actions.txt"))) : null;
                // Плохой запрос ничего не останавливает.
                StartPlan plan = Validation.Parse(request, actions);
                StopLocked();
                KillStrays();
                PrepareRunDir();

                List<string> argv = new List<string>();
                List<string> paths = new List<string>();
                foreach (KeyValuePair<string, byte[]> f in plan.Files)
                {
                    string path = Path.Combine(Paths.Run, f.Key);
                    File.WriteAllBytes(path, f.Value);
                    paths.Add(path);
                }
                foreach (object a in plan.Args)
                {
                    FileArg fa = a as FileArg;
                    argv.Add(fa == null ? (string)a : fa.Option + "=" + fa.Prefix + paths[fa.Index]);
                }

                StringBuilder cmd = new StringBuilder();
                foreach (string a in argv) { if (cmd.Length > 0) cmd.Append(' '); cmd.Append(Native.Quote(a)); }

                ProcessStartInfo psi = new ProcessStartInfo(EngineFile(modern ? "winws2.exe" : "winws.exe"), cmd.ToString());
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.StandardOutputEncoding = Encoding.UTF8;
                psi.StandardErrorEncoding = Encoding.UTF8;
                psi.WorkingDirectory = modern ? Paths.Engine : Paths.Run;
                if (modern) psi.EnvironmentVariables["EXEDIR"] = Paths.Engine;

                Process p = new Process();
                p.StartInfo = psi;
                p.EnableRaisingEvents = true;
                p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e) { OnLine(p, e.Data); };
                p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { OnLine(p, e.Data); };
                // Exited .NET вызывает под внутренней блокировкой процесса, а
                // WaitForExit в StopLocked (под нашей gate) берёт ту же блокировку:
                // ждать gate прямо в обработчике = взаимная блокировка. Поэтому —
                // через очередь пула потоков.
                p.Exited += delegate(object s, EventArgs e) { ThreadPool.QueueUserWorkItem(delegate { OnExit(p); }); };

                timestamps.Enable();
                try { p.Start(); }
                catch (Exception e)
                {
                    timestamps.Restore();
                    // Например, антивирус не дал запустить winws.exe
                    p.Dispose();
                    Log.Write("winws не запустился: " + e.Message);
                    throw new InvalidOperationException("Не удалось запустить winws: " + e.Message);
                }
                process = p;
                exited = false;
                ready = false;
                exitCode = null;
                ownerClient = client;
                try
                {
                    job = CreateKillOnCloseJob(p);
                    p.BeginOutputReadLine();
                    p.BeginErrorReadLine();
                }
                catch
                {
                    StopLocked();
                    throw;
                }
                AddLine("[служба] winws запущен (PID " + p.Id + ")");
                Log.Write("winws запущен, PID " + p.Id + ", клиент " + client);
                return StatusLocked(client, -1);
            }
        }

        public Dictionary<string, object> Stop(int client)
        {
            lock (gate)
            {
                StopLocked();
                return StatusLocked(client, -1);
            }
        }

        public Dictionary<string, object> Status(int client, long since)
        {
            lock (gate) { return StatusLocked(client, since); }
        }

        public void ClientGone(int client)
        {
            lock (gate)
            {
                if (client == ownerClient && process != null && !exited)
                {
                    Log.Write("FlowZap отключился — останавливаю winws");
                    StopLocked();
                }
            }
        }

        public void Shutdown()
        {
            lock (gate) { StopLocked(); }
        }

        void StopLocked()
        {
            if (process == null)
            {
                timestamps.Restore();
                return;
            }
            bool wasRunning = !exited;
            // До Kill: WaitForExit может вызвать Exited прямо здесь (под этой же
            // блокировкой) — остановка по запросу не должна выглядеть падением
            exited = true;
            try
            {
                if (wasRunning && !process.HasExited)
                {
                    process.Kill();
                    process.WaitForExit(5000);
                    AddLine("[служба] winws остановлен");
                    Log.Write("winws остановлен");
                }
            }
            catch (Exception e) { Log.Write("Остановка winws: " + e.Message); }
            if (job != IntPtr.Zero) { Native.CloseHandle(job); job = IntPtr.Zero; }
            timestamps.Restore();
            Process old = process;
            exited = true;
            exitCode = null;
            ready = false;
            process = null;
            // Не здесь: WaitForExit() ждёт обработчики вывода, а они берут gate
            ThreadPool.QueueUserWorkItem(delegate { Release(old); });
        }

        // Закрыть процесс, когда он вышел и его вывод дочитан, — иначе
        // дескрипторы каждого запуска (проверка — десятки) копились бы в службе
        static void Release(Process p)
        {
            try
            {
                if (!p.WaitForExit(10000)) return;
                p.WaitForExit();
                p.Dispose();
            }
            catch (Exception) { }
        }

        // Только один WinDivert-перехват на компьютер — другие winws мешали бы
        static void KillStrays()
        {
            foreach (string name in new[] { "winws", "winws2" })
            foreach (Process p in Process.GetProcessesByName(name))
            {
                try { p.Kill(); p.WaitForExit(3000); Log.Write("Завершён посторонний winws, PID " + p.Id); }
                catch (Exception) { }
                finally { p.Dispose(); }
            }
        }

        static void PrepareRunDir()
        {
            Installer.CheckNoReparse(Paths.Run);
            if (!Directory.Exists(Paths.Run))
            {
                // Закрытой, как при установке; --console без прав администратора
                // назначить владельца не может — там папка разработчика
                try { Installer.SecureDirectory(Paths.Run, false); }
                catch (Exception) { Directory.CreateDirectory(Paths.Run); }
            }
            foreach (string f in Directory.GetFiles(Paths.Run))
            {
                try { File.Delete(f); } catch (Exception) { }
            }
        }

        static IntPtr CreateKillOnCloseJob(Process p)
        {
            IntPtr handle = Native.CreateJobObject(IntPtr.Zero, null);
            if (handle == IntPtr.Zero) return IntPtr.Zero;
            Native.JOBOBJECT_EXTENDED_LIMIT_INFORMATION info = new Native.JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
            info.BasicLimitInformation.LimitFlags = Native.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            bool ok = Native.SetInformationJobObject(handle, Native.JobObjectExtendedLimitInformation, ref info,
                (uint)Marshal.SizeOf(typeof(Native.JOBOBJECT_EXTENDED_LIMIT_INFORMATION)));
            if (ok) ok = Native.AssignProcessToJobObject(handle, p.Handle);
            if (!ok)
            {
                Log.Write("Job-объект не создан: " + Marshal.GetLastWin32Error());
                Native.CloseHandle(handle);
                return IntPtr.Zero;
            }
            return handle;
        }

        void OnLine(Process p, string line)
        {
            if (line == null) return;
            lock (gate)
            {
                if (p != process) return;
                AddLine(line);
                if (line.IndexOf(Const.ReadyMark, StringComparison.OrdinalIgnoreCase) >= 0) ready = true;
            }
        }

        void OnExit(Process p)
        {
            lock (gate)
            {
                if (p != process || exited) return;
                timestamps.Restore();
                exited = true;
                ready = false;
                try { exitCode = p.ExitCode; } catch (Exception) { exitCode = -1; }
                AddLine("[служба] winws завершился с кодом " + exitCode);
                Log.Write("winws завершился сам, код " + exitCode);
            }
        }

        void AddLine(string line)
        {
            seq++;
            lines.AddLast(new KeyValuePair<long, string>(seq, line));
            while (lines.Count > Const.MaxLines) lines.RemoveFirst();
        }

        Dictionary<string, object> StatusLocked(int client, long since)
        {
            bool running = process != null && !exited;
            Dictionary<string, object> s = new Dictionary<string, object>();
            s["ok"] = true;
            s["protocol"] = Const.Protocol;
            s["version"] = Const.Version;
            s["running"] = running;
            s["ready"] = running && ready;
            s["pid"] = running ? (object)process.Id : null;
            s["exit_code"] = exitCode;
            s["owner"] = running && client == ownerClient;
            if (engineVersion == null) engineVersion = ReadEngineVersion();
            s["engine_version"] = engineVersion;
            s["features"] = new[] { "app-update", "zapret2", "dns-restore" };
            s["seq"] = seq;
            if (since >= 0)
            {
                List<string> fresh = new List<string>();
                foreach (KeyValuePair<long, string> l in lines)
                    if (l.Key > since) fresh.Add(l.Value);
                s["lines"] = fresh;
            }
            return s;
        }

        public static string ReadEngineVersion()
        {
            try
            {
                string f = EngineFile("version.txt");
                return File.Exists(f) ? File.ReadAllText(f).Trim() : "";
            }
            catch (Exception) { return ""; }
        }
    }

    // ── Обновление winws (zapret Flowseal) ────────────────────────────────

    static class EngineUpdater
    {
        const string Repo = "Flowseal/zapret-discord-youtube";
        const string Mirror = "https://sourceforge.net/projects/flowseal.mirror/files/";
        const int MaxZip = 64 * 1024 * 1024;
        static readonly Regex Tag = new Regex(@"\A[A-Za-z0-9._-]{1,40}\z");
        static readonly object Gate = new object();

        public static Dictionary<string, object> Update(string tag, Engine engine)
        {
            if (!string.IsNullOrEmpty(tag) && !Tag.IsMatch(tag)) throw new ArgumentException("Некорректная версия zapret");
            lock (Gate)     // два обновления сразу не нужны
            {
                ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12 | (SecurityProtocolType)12288; // + TLS 1.3
                Dictionary<string, object> release = PinnedRelease(tag);
                if (release == null)
                {
                    JavaScriptSerializer json = new JavaScriptSerializer();
                    string api = "https://api.github.com/repos/" + Repo + "/releases/" +
                                 (string.IsNullOrEmpty(tag) ? "latest" : "tags/" + Uri.EscapeDataString(tag));
                    try { release = json.DeserializeObject(Encoding.UTF8.GetString(Fetch(api, 1024 * 1024))) as Dictionary<string, object>; }
                    catch (WebException e)
                    {
                        HttpWebResponse r = e.Response as HttpWebResponse;
                        if (r != null && r.StatusCode == HttpStatusCode.NotFound)
                            throw new InvalidOperationException("На GitHub нет релиза zapret " + tag);
                        throw new InvalidOperationException("GitHub недоступен — не удалось узнать о релизе zapret (" + e.Message + ")");
                    }
                }
                if (release == null || !(release.ContainsKey("tag_name") && release["tag_name"] is string))
                    throw new InvalidOperationException("GitHub вернул непонятный ответ о релизе zapret");
                string realTag = (string)release["tag_name"];
                if (!Tag.IsMatch(realTag)) throw new InvalidOperationException("Некорректная версия релиза zapret");

                Dictionary<string, object> asset = null;
                object[] assets = release.ContainsKey("assets") ? release["assets"] as object[] : null;
                if (assets != null)
                    foreach (object o in assets)
                    {
                        Dictionary<string, object> a = o as Dictionary<string, object>;
                        string name = a != null && a.ContainsKey("name") ? (a["name"] as string ?? "").ToLowerInvariant() : "";
                        if (name.StartsWith("zapret") && name.EndsWith(".zip")) { asset = a; break; }
                    }
                if (asset == null) throw new InvalidOperationException("В релизе zapret " + realTag + " нет архива");
                string fileName = (string)asset["name"];
                long size = asset.ContainsKey("size") ? Convert.ToInt64(asset["size"]) : 0;
                string digest = asset.ContainsKey("digest") ? (asset["digest"] as string ?? "") : "";
                if (!digest.StartsWith("sha256:"))
                    throw new InvalidOperationException("В релизе zapret нет контрольной суммы — обновление отменено");
                string sha = digest.Substring(7).ToLowerInvariant();

                byte[] zip = null;
                string githubError = null;
                try { zip = Verified(Fetch((string)asset["browser_download_url"], MaxZip), size, sha); }
                catch (Exception e) { githubError = e.Message; }
                if (zip == null)
                {
                    Log.Write("zapret с GitHub: " + githubError + " — пробую зеркало SourceForge");
                    try { zip = Verified(Fetch(Mirror + Uri.EscapeDataString(realTag) + "/" + Uri.EscapeDataString(fileName) + "/download", MaxZip), size, sha); }
                    catch (Exception e)
                    {
                        Log.Write("zapret с SourceForge: " + e.Message);
                        throw new InvalidOperationException("Не удалось скачать zapret " + realTag + " ни с GitHub, ни с зеркала");
                    }
                }

                string staging = Paths.Engine + ".new";
                DeleteDir(staging);
                Directory.CreateDirectory(staging);
                using (ZipArchive archive = new ZipArchive(new MemoryStream(zip), ZipArchiveMode.Read))
                {
                    bool modern = Const.IsZapret2(realTag);
                    foreach (string f in modern ? Const.Engine2Bin : Const.EngineFiles)
                        ExtractEngineFile(archive, "bin/" + f, Path.Combine(staging, f));
                    if (modern)
                    {
                        Directory.CreateDirectory(Path.Combine(staging, "lua"));
                        foreach (string f in Const.Engine2Lua)
                            ExtractEngineFile(archive, "lua/" + f, Path.Combine(staging, "lua", f));
                        string blobs = File.ReadAllText(Path.Combine(staging, "lua", "blobs.lua"));
                        HashSet<string> blobFiles = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                        foreach (Match match in Regex.Matches(blobs, @"""([A-Za-z0-9_-]+\.bin)"""))
                            blobFiles.Add(match.Groups[1].Value);
                        if (blobFiles.Count == 0) throw new InvalidOperationException("В архиве нет списка бинарных данных Zapret 2");
                        foreach (string f in blobFiles)
                            ExtractEngineFile(archive, "bin/" + f, Path.Combine(staging, f));
                        WriteLuaActions(archive, staging);
                    }
                }
                File.WriteAllText(Path.Combine(staging, "version.txt"), realTag);
                engine.ReplaceEngine(staging);
                Log.Write("winws обновлён до zapret " + realTag + " (sha256 совпал)");
                Dictionary<string, object> result = new Dictionary<string, object>();
                result["ok"] = true;
                result["engine_version"] = realTag;
                return result;
            }
        }

        static Dictionary<string, object> PinnedRelease(string tag)
        {
            string version = (tag ?? "").TrimStart('v', 'V');
            string sha;
            switch (version)
            {
                case Const.Zapret2Tag:
                    sha = "d684dd566ff286a4c4fc5615e06455058859f01e98142e2853468a9509ac3d70";
                    break;
                case "1.10.4":
                    sha = "291af673bd0238506f9548e0e94ca0abf244000f4c9a06960544fb01c5f97b34";
                    break;
                default:
                    return null;
            }
            // Публичные SHA-256 из списка файлов соответствующих релизов Flowseal.
            string name = "zapret-discord-youtube-" + version + ".zip";
            return new Dictionary<string, object> {
                { "tag_name", version },
                { "assets", new object[] { new Dictionary<string, object> {
                    { "name", name },
                    { "browser_download_url", "https://github.com/" + Repo + "/releases/download/" + version + "/" + name },
                    { "digest", "sha256:" + sha }
                } } }
            };
        }

        static void ExtractEngineFile(ZipArchive archive, string relative, string destination)
        {
            ZipArchiveEntry found = null;
            foreach (ZipArchiveEntry entry in archive.Entries)
            {
                string full = entry.FullName.Replace('\\', '/');
                if (!full.Equals(relative, StringComparison.OrdinalIgnoreCase) &&
                    !full.EndsWith("/" + relative, StringComparison.OrdinalIgnoreCase)) continue;
                if (found != null) throw new InvalidOperationException("Дублирующийся файл zapret: " + relative);
                found = entry;
            }
            if (found == null || found.Length == 0 || found.Length > MaxZip)
                throw new InvalidOperationException("В архиве zapret нет корректного файла " + relative);
            using (Stream source = found.Open())
            using (FileStream target = File.Create(destination))
                source.CopyTo(target);
        }

        static void WriteLuaActions(ZipArchive archive, string staging)
        {
            HashSet<string> actions = new HashSet<string>();
            foreach (ZipArchiveEntry entry in archive.Entries)
            {
                if (!entry.Name.StartsWith("general", StringComparison.OrdinalIgnoreCase) ||
                    !entry.Name.EndsWith(".bat", StringComparison.OrdinalIgnoreCase)) continue;
                if (entry.Length > 256 * 1024) throw new InvalidOperationException("Слишком большой пресет zapret");
                using (StreamReader reader = new StreamReader(entry.Open()))
                    foreach (Match match in Regex.Matches(reader.ReadToEnd(), @"--lua-desync=([A-Za-z0-9._,:+=!-]+)"))
                        actions.Add(match.Groups[1].Value);
            }
            if (actions.Count == 0) throw new InvalidOperationException("В архиве нет действий Lua Zapret 2");
            actions.UnionWith(new[] {
                "wssize_first_retry", "wssize_compensate", "wssize:wsize=1:scale=1",
                "fake:blob=gz:tcp_seq=-10000:tcp_ack=-66000:ip_id=zero:repeats=5",
                "multidisorder:pos=1,midsld:ip_id=zero",
                "multidisorder:pos=1,midsld-1:ip_id=zero",
                "multidisorder:pos=1,sld+2,midsld+2,endhost-3:ip_id=zero"
            });
            File.WriteAllLines(Path.Combine(staging, "lua-actions.txt"), actions);
        }

        static byte[] Verified(byte[] data, long size, string sha)
        {
            if (size > 0 && data.Length != size) throw new IOException("размер " + data.Length + " вместо " + size);
            using (SHA256 h = SHA256.Create())
            {
                StringBuilder hex = new StringBuilder();
                foreach (byte b in h.ComputeHash(data)) hex.Append(b.ToString("x2"));
                if (hex.ToString() != sha) throw new IOException("sha256 не совпал");
            }
            return data;
        }

        static byte[] Fetch(string url, int limit)
        {
            HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
            req.UserAgent = "FlowZap-Service/" + Const.Version;
            req.Accept = url.Contains("api.github.com") ? "application/vnd.github+json" : "*/*";
            req.Timeout = 20000;
            req.ReadWriteTimeout = 60000;
            req.AllowAutoRedirect = true;
            req.MaximumAutomaticRedirections = 10;
            using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
            using (Stream s = resp.GetResponseStream())
            using (MemoryStream ms = new MemoryStream())
            {
                byte[] buffer = new byte[65536];
                int n;
                while ((n = s.Read(buffer, 0, buffer.Length)) > 0)
                {
                    ms.Write(buffer, 0, n);
                    if (ms.Length > limit) throw new IOException("слишком большой файл");
                }
                return ms.ToArray();
            }
        }

        static void DeleteDir(string path)
        {
            if (!Directory.Exists(path)) return;
            Installer.CheckNoReparse(path);
            Directory.Delete(path, true);
        }
    }

    // ── Обновление самого FlowZap ─────────────────────────────────────────
    //
    // Замена FlowZap.exe и _internal\ после закрытия FlowZap — то же, что
    // скрипт PowerShell в core/updates/app.py, но делает это процесс, который
    // не заменяется, не умирает вместе с приложением и не зависит от
    // PowerShell (политики, антивирус, кодировки путей). Подпись архива уже
    // проверил FlowZap и распаковал его рядом с собой (_flowzap_update_*).
    //
    // Безопасность: со всеми файлами служба работает от имени того, кто
    // попросил (олицетворение клиента канала), — с его правами, а не с
    // правами системы. Через неё нельзя прочитать, заменить или удалить то,
    // что пользователь не может сам; ссылки и junction в папке FlowZap ничего
    // не дают. Новый FlowZap запускается тоже от его имени и в его сеансе.
    sealed class AppUpdate
    {
        const int MinWait = 5, MaxWait = 300, DefaultWait = 90;
        static int busy;    // одно обновление за раз

        WindowsIdentity user;
        Process app;
        int wait;
        string exe, dir, payload, newExe, newInt, curInt, exeOld, intOld, userLog;

        public static Dictionary<string, object> Begin(Dictionary<string, object> request, NamedPipeServerStream pipe, uint pid)
        {
            string exeArg = request.ContainsKey("exe") ? request["exe"] as string : null;
            string payloadArg = request.ContainsKey("payload") ? request["payload"] as string : null;
            if (string.IsNullOrEmpty(exeArg) || string.IsNullOrEmpty(payloadArg) || pid == 0)
                throw new ArgumentException("Некорректный запрос на обновление FlowZap");
            int wait = request.ContainsKey("wait") ? Convert.ToInt32(request["wait"]) : DefaultWait;
            if (Interlocked.CompareExchange(ref busy, 1, 0) != 0)
                throw new InvalidOperationException("Обновление FlowZap уже идёт");

            AppUpdate u = new AppUpdate();
            try
            {
                u.user = ClientIdentity(pipe);
                // Процесс FlowZap открываем сейчас, пока он на связи: ждать будем
                // именно его, а не программу, которой Windows потом отдаст тот же PID
                u.app = Process.GetProcessById((int)pid);
                IntPtr handle = u.app.Handle;
                u.wait = Math.Max(MinWait, Math.Min(MaxWait, wait));
                u.exe = Path.GetFullPath(exeArg);
                u.dir = Path.GetDirectoryName(u.exe);
                u.payload = Path.GetFullPath(payloadArg).TrimEnd('\\');
                u.newExe = Path.Combine(u.payload, "FlowZap.exe");
                u.newInt = Path.Combine(u.payload, "_internal");
                u.curInt = Path.Combine(u.dir, "_internal");
                u.exeOld = u.exe + ".old";
                u.intOld = u.curInt + ".old";
                u.userLog = Path.Combine(u.dir, "logs", "update.log");

                string error = null;
                u.AsUser(delegate { error = u.Check(); });
                if (error != null) throw new ArgumentException(error);

                // До запуска потока: после Start() объект принадлежит ему (Release)
                Log.Write("Обновление FlowZap принято: " + u.exe + " (жду закрытия PID " + pid + ", пользователь " + u.user.Name + ")");
                Thread t = new Thread(u.Run);
                t.IsBackground = true;
                t.Name = "app-update";
                t.Start();
            }
            catch (Exception)
            {
                u.Release();
                throw;
            }
            Dictionary<string, object> result = new Dictionary<string, object>();
            result["ok"] = true;
            result["accepted"] = true;
            return result;
        }

        // Кто на том конце канала. FlowZap подключается для этой команды с
        // уровнем «олицетворение» (обычное соединение — только «опознание»)
        static WindowsIdentity ClientIdentity(NamedPipeServerStream pipe)
        {
            WindowsIdentity result = null;
            pipe.RunAsClient(delegate
            {
                using (WindowsIdentity current = WindowsIdentity.GetCurrent(true))
                    if (current != null) result = new WindowsIdentity(current.Token);
            });
            if (result == null) throw new InvalidOperationException("Не удалось определить пользователя FlowZap");
            if (result.ImpersonationLevel != TokenImpersonationLevel.Impersonation &&
                result.ImpersonationLevel != TokenImpersonationLevel.Delegation)
            {
                result.Dispose();
                throw new InvalidOperationException("FlowZap подключился без права действовать от имени пользователя");
            }
            return result;
        }

        void Release()
        {
            if (app != null) { app.Dispose(); app = null; }
            if (user != null) { user.Dispose(); user = null; }
            Interlocked.Exchange(ref busy, 0);
        }

        void AsUser(Action action)
        {
            using (WindowsImpersonationContext context = user.Impersonate())
                action();
        }

        string Check()
        {
            if (!string.Equals(Path.GetFileName(exe), "FlowZap.exe", StringComparison.OrdinalIgnoreCase))
                return "Обновлять можно только FlowZap.exe";
            if (!File.Exists(exe)) return "Не найден " + exe;
            if (!OnLocalDisk(exe)) return "Обновлять службой можно только FlowZap на диске этого компьютера";
            if (!string.Equals(Path.GetDirectoryName(payload), dir, StringComparison.OrdinalIgnoreCase) ||
                !Path.GetFileName(payload).StartsWith("_flowzap_update_", StringComparison.OrdinalIgnoreCase))
                return "Папка обновления должна лежать рядом с FlowZap.exe";
            if (!File.Exists(newExe)) return "В папке обновления нет FlowZap.exe";
            return null;
        }

        // Файл на диске этого компьютера — не в сетевой папке и не ссылка на
        // неё (путь — после всех ссылок). Запуск FlowZap (CreateProcessAsUser)
        // открывает exe правами службы: сетевой путь заставил бы компьютер
        // подключиться к чужому серверу от своего имени. Вызывать от имени
        // пользователя (AsUser): его сетевые диски и права.
        static bool OnLocalDisk(string path)
        {
            try
            {
                string final;
                using (FileStream f = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                {
                    StringBuilder sb = new StringBuilder(1024);
                    uint n = Native.GetFinalPathNameByHandle(f.SafeFileHandle, sb, (uint)sb.Capacity, 0);
                    if (n == 0 || n >= sb.Capacity) return false;
                    final = sb.ToString();
                }
                if (final.StartsWith(@"\\?\")) final = final.Substring(4);
                // \\?\UNC\сервер\... и прочее без буквы диска — не локальное
                if (final.Length < 3 || final[1] != ':' || final[2] != '\\') return false;
                DriveType type = new DriveInfo(final.Substring(0, 3)).DriveType;
                return type == DriveType.Fixed || type == DriveType.Removable;
            }
            catch (Exception) { return false; }
        }

        void Run()
        {
            try
            {
                bool closed;
                try { closed = app.WaitForExit(wait * 1000); }
                catch (Exception) { closed = true; }
                if (!closed)
                {
                    AsUser(delegate
                    {
                        UserLog("Обновление отменено: FlowZap не закрылся за " + wait + " с");
                        DeleteDir(payload);
                    });
                    Log.Write("Обновление FlowZap отменено: приложение не закрылось за " + wait + " с");
                    return;
                }
                bool ok = false, haveExe = false;
                AsUser(delegate
                {
                    ok = Swap();
                    DeleteDir(payload);
                    // Ещё раз: за время ожидания exe могли заменить ссылкой
                    haveExe = File.Exists(exe) && OnLocalDisk(exe);
                });
                Log.Write(ok ? "Обновление FlowZap установлено"
                             : "Обновление FlowZap не встало, вернул прежнюю версию (подробности в logs\\update.log FlowZap)");
                if (haveExe) Launch();
            }
            catch (Exception e)
            {
                Log.Write("Обновление FlowZap: " + e);
            }
            finally
            {
                Release();
            }
        }

        // Старое в сторону, новое на место; при любой ошибке — всё как было
        bool Swap()
        {
            TryDeleteFile(exeOld);
            if (!TryMove(exe, exeOld, false)) { UserLog("Обновление отменено: FlowZap.exe занят"); return false; }
            bool intMoved = false;
            if (Directory.Exists(newInt))
            {
                DeleteDir(intOld);
                if (Directory.Exists(curInt))
                {
                    if (!TryMove(curInt, intOld, true))
                    {
                        RestoreExe();
                        UserLog("Обновление отменено: папка _internal занята");
                        return false;
                    }
                    intMoved = true;
                }
                if (!TryMove(newInt, curInt, true))
                {
                    if (intMoved) RestoreInt();
                    RestoreExe();
                    UserLog("Откат: новая папка _internal не встала на место");
                    return false;
                }
            }
            if (!TryMove(newExe, exe, false))
            {
                if (intMoved) RestoreInt();
                RestoreExe();
                UserLog("Откат: новый FlowZap.exe не встал на место");
                return false;
            }
            TryDeleteFile(exeOld);
            DeleteDir(intOld);
            UserLog("Обновление установлено службой: " + exe);
            return true;
        }

        void RestoreExe()
        {
            if (File.Exists(exeOld)) TryMove(exeOld, exe, false);
        }

        void RestoreInt()
        {
            if (!Directory.Exists(intOld)) return;
            DeleteDir(curInt);
            TryMove(intOld, curInt, true);
        }

        // Несколько попыток: антивирус или индексатор могут ненадолго держать файл
        bool TryMove(string from, string to, bool isDir)
        {
            string last = null;
            for (int i = 0; i < 20; i++)
            {
                try
                {
                    if (isDir) Directory.Move(from, to);
                    else File.Move(from, to);
                    return true;
                }
                catch (Exception e)
                {
                    last = e.Message;
                    Thread.Sleep(500);
                }
            }
            UserLog("Не удалось перенести " + from + " → " + to + ": " + last);
            return false;
        }

        static void TryDeleteFile(string path)
        {
            try { if (File.Exists(path)) File.Delete(path); } catch (Exception) { }
        }

        static void DeleteDir(string path)
        {
            for (int i = 0; i < 5 && Directory.Exists(path); i++)
            {
                try { Directory.Delete(path, true); }
                catch (Exception) { Thread.Sleep(300); }
            }
        }

        void UserLog(string message)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(userLog));
                File.AppendAllText(userLog, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " " + message + Environment.NewLine, Encoding.UTF8);
            }
            catch (Exception) { }
        }

        // Запустить новый FlowZap от имени пользователя в его сеансе, с его
        // переменными окружения (не системными: иначе APPDATA, TEMP — чужие)
        void Launch()
        {
            IntPtr primary = IntPtr.Zero, env = IntPtr.Zero;
            try
            {
                if (!Native.DuplicateTokenEx(user.Token, Native.TOKEN_ALL_ACCESS, IntPtr.Zero,
                        Native.SecurityImpersonation, Native.TokenPrimary, out primary))
                    throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
                if (!Native.CreateEnvironmentBlock(out env, primary, false)) env = IntPtr.Zero;
                Native.STARTUPINFO si = new Native.STARTUPINFO();
                si.cb = Marshal.SizeOf(typeof(Native.STARTUPINFO));
                si.lpDesktop = @"winsta0\default";
                Native.PROCESS_INFORMATION pi;
                if (!Native.CreateProcessAsUser(primary, exe, new StringBuilder(Native.Quote(exe)), IntPtr.Zero, IntPtr.Zero,
                        false, env != IntPtr.Zero ? Native.CREATE_UNICODE_ENVIRONMENT : 0, env, dir, ref si, out pi))
                {
                    int error = Marshal.GetLastWin32Error();
                    // --console (разработка): у обычного процесса нет права
                    // запускать от чужого маркера, а пользователь и так тот же
                    if (error == Native.ERROR_PRIVILEGE_NOT_HELD && Const.ConsoleMode)
                    {
                        ProcessStartInfo psi = new ProcessStartInfo(exe);
                        psi.UseShellExecute = false;
                        psi.WorkingDirectory = dir;
                        using (Process p = Process.Start(psi))
                            Log.Write("FlowZap запущен заново (консольный режим), PID " + p.Id);
                        return;
                    }
                    throw new System.ComponentModel.Win32Exception(error);
                }
                Native.CloseHandle(pi.hThread);
                Native.CloseHandle(pi.hProcess);
                Log.Write("FlowZap запущен заново, PID " + pi.dwProcessId);
            }
            catch (Exception e)
            {
                Log.Write("Не удалось запустить FlowZap после обновления: " + e.Message);
            }
            finally
            {
                if (env != IntPtr.Zero) Native.DestroyEnvironmentBlock(env);
                if (primary != IntPtr.Zero) Native.CloseHandle(primary);
            }
        }
    }

    // ── DNS ───────────────────────────────────────────────────────────────

    // Сначала напрямую через Windows API (DnsApi — доли секунды). Не вышло
    // (старая Windows без нужной функции, ошибка, Windows не приняла адреса) —
    // то же действие через PowerShell: медленно (первый запуск после загрузки
    // Windows — до 15 с), зато работает везде.
    sealed class DnsControl
    {
        readonly object gate = new object();
        int owner;          // кто включил DNS: его отключение сбрасывает DNS

        public Dictionary<string, object> Set(object[] servers, int client)
        {
            List<IPAddress> addresses = new List<IPAddress>();
            if (servers != null)
                foreach (object o in servers)
                {
                    IPAddress ip;
                    string text = o as string;
                    if (text == null || text.IndexOf('%') >= 0 || !IPAddress.TryParse(text, out ip) ||
                        (ip.AddressFamily != AddressFamily.InterNetwork && ip.AddressFamily != AddressFamily.InterNetworkV6))
                        throw new ArgumentException("Не IP-адрес: " + text);
                    addresses.Add(ip);
                }
            if (addresses.Count == 0 || addresses.Count > 8) throw new ArgumentException("Нужны IP-адреса DNS");
            lock (gate)
            {
                // До Run: если адреса встали лишь частично и Run бросил ошибку,
                // отключение этого FlowZap всё равно сбросит DNS
                owner = client;
                Dictionary<string, object> result = DnsApi.Apply(true, addresses);
                if (((List<string>)result["adapters"]).Count > 0)
                    Log.Write("DNS установлен: " + string.Join(", ", addresses) + " (клиент " + client + ", " + result["method"] + ")");
                return result;
            }
        }

        public Dictionary<string, object> Reset(string reason)
        {
            lock (gate)
            {
                Dictionary<string, object> result = DnsApi.Apply(false, new List<IPAddress>());
                if (((List<object>)result["failed"]).Count == 0) owner = 0;
                Log.Write("Восстановление DNS (" + result["method"] + ")" + (reason == null ? "" : " — " + reason));
                return result;
            }
        }

        public void ClientGone(int client)
        {
            lock (gate)
            {
                if (owner == 0 || owner != client) return;
                try { Reset("FlowZap отключился"); }
                catch (Exception e) { Log.Write("Восстановление DNS: " + e.Message); }
            }
        }

        public void Shutdown()
        {
            lock (gate)
            {
                if (owner == 0) return;
                try { Reset("служба останавливается"); }
                catch (Exception e) { Log.Write("Восстановление DNS: " + e.Message); }
            }
        }
    }

    static class DnsApi
    {
        [StructLayout(LayoutKind.Sequential)]
        struct DNS_INTERFACE_SETTINGS
        {
            public uint Version;
            public ulong Flags;
            public IntPtr Domain;
            public IntPtr NameServer;
            public IntPtr SearchList;
            public uint RegistrationEnabled;
            public uint RegisterAdapterName;
            public uint EnableLLMNR;
            public uint QueryAdapterName;
            public IntPtr ProfileNameServer;
        }

        const uint DNS_INTERFACE_SETTINGS_VERSION1 = 1;
        const ulong DNS_SETTING_IPV6 = 0x1;
        const ulong DNS_SETTING_NAMESERVER = 0x2;
        const ushort AF_UNSPEC = 0;

        // MIB_IPFORWARD_TABLE2: NumEntries, выравнивание до 8, затем строки
        // MIB_IPFORWARD_ROW2 по 104 байта; в строке InterfaceIndex — смещение 8,
        // DestinationPrefix.PrefixLength — 40 (0 = маршрут по умолчанию).
        const int RouteRowsOffset = 8, RouteRowSize = 104, RouteIfIndex = 8, RouteFamily = 12, RoutePrefixLength = 40;

        [DllImport("iphlpapi.dll")]
        static extern int SetInterfaceDnsSettings(Guid iface, ref DNS_INTERFACE_SETTINGS settings);

        [DllImport("iphlpapi.dll")]
        static extern int GetInterfaceDnsSettings(Guid iface, ref DNS_INTERFACE_SETTINGS settings);

        [DllImport("iphlpapi.dll")]
        static extern void FreeInterfaceDnsSettings(ref DNS_INTERFACE_SETTINGS settings);

        [DllImport("iphlpapi.dll")]
        static extern int GetIpForwardTable2(ushort family, out IntPtr table);

        [DllImport("iphlpapi.dll")]
        static extern void FreeMibTable(IntPtr memory);

        [DllImport("dnsapi.dll")]
        static extern bool DnsFlushResolverCache();

        sealed class Adapter
        {
            public string Name;
            public Guid Id;
            public int Index;
            public NetworkInterfaceType Type;
            public bool Missing;
        }

        static string DescribeDns(string value)
        {
            if (value == "-") return "недоступно";
            return value.Length == 0 ? "авто" : value;
        }

        static string DescribeDns(string[] values)
        {
            return "IPv4=" + DescribeDns(values[0]) + ", IPv6=" + DescribeDns(values[1]);
        }

        static string ReadResult(Guid id)
        {
            try { return DescribeDns(new[] { Original(id, false), Original(id, true) }); }
            catch (Exception e) { return "ошибка чтения: " + e.Message; }
        }

        // Исходный список хранится до успешного восстановления, в том числе
        // при смене пары, перезапуске службы и временном отключении адаптера.
        const string BackupKey = @"SOFTWARE\FlowZap\DnsBackup";

        public static Dictionary<string, object> Apply(bool enable, List<IPAddress> addresses)
        {
            List<Adapter> targets = new List<Adapter>();
            List<string> done = new List<string>();
            List<object> failed = new List<object>();
            List<string> diagnostics = new List<string>();
            bool fallback = false;
            using (RegistryKey backup = Registry.LocalMachine.CreateSubKey(BackupKey))
            {
                if (enable)
                {
                    targets = UpAdapters(diagnostics);
                    Dictionary<int, string> gateways = DefaultRouteInterfaces();
                    List<Adapter> routed = targets.FindAll(a => gateways.ContainsKey(a.Index));
                    foreach (Adapter candidate in targets)
                    {
                        string route;
                        bool hasRoute = gateways.TryGetValue(candidate.Index, out route);
                        string decision = hasRoute ? "выбран" : "пропущен";
                        diagnostics.Add(candidate.Name + " (" + candidate.Type + ", индекс " + candidate.Index
                            + ") | маршрут по умолчанию: " + (route ?? "нет") + " | " + decision);
                    }
                    targets = routed;
                    if (targets.Count == 0) diagnostics.Add("Нет активных адаптеров с маршрутом по умолчанию");
                }
                else
                {
                    Dictionary<Guid, string> names = new Dictionary<Guid, string>();
                    bool enumerated = false;
                    try
                    {
                        foreach (NetworkInterface ni in NetworkInterface.GetAllNetworkInterfaces())
                        {
                            Guid id;
                            if (Guid.TryParse(ni.Id, out id)) names[id] = ni.Name;
                        }
                        enumerated = true;
                    }
                    catch (Exception e) { diagnostics.Add("Не удалось прочитать имена адаптеров: " + e.Message); }
                    foreach (string key in backup.GetValueNames())
                    {
                        Guid id;
                        if (!Guid.TryParse(key, out id)) continue;
                        string name;
                        bool found = names.TryGetValue(id, out name);
                        targets.Add(new Adapter { Id = id, Name = name ?? key, Missing = enumerated && !found });
                    }
                }
                foreach (Adapter adapter in targets)
                {
                    bool adapterFallback = false;
                    string key = adapter.Id.ToString("B");
                    try
                    {
                        string[] saved = ReadBackup(backup, key);
                        if (saved == null && !enable) continue;
                        string[] current = { Original(adapter.Id, false), Original(adapter.Id, true) };
                        diagnostics.Add(adapter.Name + (enable ? " | до применения: " : " | до восстановления: ")
                            + DescribeDns(current));
                        if (saved == null) saved = (string[])current.Clone();
                        if (saved.Length != 2) throw new InvalidDataException("Повреждена копия DNS");
                        if (saved[0] == "-" && saved[1] == "-")
                            throw new InvalidOperationException("Не удалось прочитать параметры адаптера");
                        // Сохраняем копию до следующего восстановления, если интерфейс вернётся.
                        if (!enable && adapter.Missing && current[0] == "-" && current[1] == "-")
                        {
                            diagnostics.Add(adapter.Name + " | адаптер отсутствует, восстановление DNS отложено");
                            continue;
                        }
                        if (enable)
                        {
                            string[] desired = { Servers(addresses, AddressFamily.InterNetwork),
                                                 Servers(addresses, AddressFamily.InterNetworkV6) };
                            for (int i = 0; i < 2; i++)
                            {
                                if (current[i] == "-" && desired[i].Length > 0)
                                    throw new InvalidOperationException("Семейство адресов недоступно");
                                if (saved[i] == "-") saved[i] = current[i];
                            }
                            backup.SetValue(key, string.Join("|", saved), RegistryValueKind.String);
                            backup.Flush();
                            try { WriteSettings(adapter.Id, desired, current, ref adapterFallback); }
                            catch
                            {
                                diagnostics.Add(adapter.Name + " | ошибка применения, возвращаю предыдущие значения");
                                WriteSettings(adapter.Id, current, current, ref adapterFallback);
                                if (current[0] == saved[0] && current[1] == saved[1]) backup.DeleteValue(key);
                                throw;
                            }
                        }
                        else
                        {
                            WriteSettings(adapter.Id, saved, saved, ref adapterFallback);
                            backup.DeleteValue(key);
                        }
                        diagnostics.Add(adapter.Name + (enable ? " | после применения: " : " | после восстановления: ")
                            + ReadResult(adapter.Id) + (adapterFallback ? " | использован PowerShell" : ""));
                        done.Add(adapter.Name);
                    }
                    catch (Exception e)
                    {
                        diagnostics.Add(adapter.Name + " | ошибка: " + e.Message + " | итог: " + ReadResult(adapter.Id));
                        failed.Add(new Dictionary<string, object> { { "name", adapter.Name }, { "error", e.Message } });
                    }
                    fallback |= adapterFallback;
                }
            }
            foreach (string line in diagnostics) Log.Write("DNS: " + line);
            if (done.Count > 0)
                try { DnsFlushResolverCache(); } catch (EntryPointNotFoundException) { }
            return new Dictionary<string, object> {
                { "ok", true }, { "no_adapter", enable && targets.Count == 0 },
                { "diagnostics", diagnostics }, { "adapters", done }, { "failed", failed }, { "method", fallback ? "powershell" : "api" }
            };
        }

        static string[] ReadBackup(RegistryKey backup, string key)
        {
            string value = (string)backup.GetValue(key);
            return value == null ? null : value.Split('|');
        }

        // NameServer содержит только ручные адреса. Полученные по DHCP
        // адреса нельзя записывать обратно как статические.
        static string Original(Guid id, bool ipv6)
        {
            string path = @"SYSTEM\CurrentControlSet\Services\" + (ipv6 ? "Tcpip6" : "Tcpip")
                + @"\Parameters\Interfaces\" + id.ToString("B");
            using (RegistryKey key = Registry.LocalMachine.OpenSubKey(path))
            {
                if (key == null) return "-";
                return Normalize((string)key.GetValue("NameServer", ""));
            }
        }

        static void WriteSettings(Guid id, string[] values, string[] available, ref bool fallback)
        {
            for (int i = 0; i < 2; i++)
                if (available[i] != "-") WriteFamily(id, i == 1, values[i], ref fallback);
        }

        static void WriteFamily(Guid id, bool ipv6, string servers, ref bool fallback)
        {
            string before = Original(id, ipv6);
            if (before == servers) return;
            if (before == "-") throw new InvalidOperationException("Адаптер недоступен");
            try
            {
                if (ApplyFamily(id, ipv6, servers) == null && Original(id, ipv6) == servers) return;
            }
            catch (EntryPointNotFoundException) { }
            fallback = true;
            // В команду попадают только GUID и проверенные числовые адреса.
            List<string> values = new List<string>();
            foreach (string address in servers.Split(new[] { ',' }, StringSplitOptions.RemoveEmptyEntries))
                values.Add("'" + IPAddress.Parse(address).ToString() + "'");
            string script = "$ErrorActionPreference='Stop'; $a=Get-NetAdapter -IncludeHidden | Where-Object { $_.InterfaceGuid -eq [guid]'"
                + id + "' }; if (!$a) { throw 'DNS' }; Get-DnsClientServerAddress -InterfaceIndex $a.ifIndex -AddressFamily "
                + (ipv6 ? "IPv6" : "IPv4") + " | Set-DnsClientServerAddress "
                + (values.Count == 0 ? "-ResetServerAddresses" : "-ServerAddresses @(" + string.Join(",", values) + ")");
            ProcessStartInfo psi = new ProcessStartInfo(
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), @"WindowsPowerShell\v1.0\powershell.exe"),
                "-NoProfile -NonInteractive -EncodedCommand " + Convert.ToBase64String(Encoding.Unicode.GetBytes(script)));
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            using (Process process = Process.Start(psi))
            {
                if (!process.WaitForExit(30000))
                {
                    process.Kill();
                    throw new System.TimeoutException("Windows не ответила вовремя");
                }
                if (process.ExitCode != 0 || Original(id, ipv6) != servers)
                    throw new InvalidOperationException("Windows не применила DNS");
            }
        }

        // null — на адаптере теперь ровно эти адреса этого семейства
        // (servers = "" — автоматический DNS), иначе текст ошибки.
        static string ApplyFamily(Guid id, bool ipv6, string servers)
        {
            int setError = Call(id, ipv6, servers);
            string now;
            int readError = Read(id, ipv6, out now);
            if (readError == 0 && Normalize(now) == Normalize(servers)) return null;
            // Семейство не настроено на адаптере (например, IPv6 выключен) —
            // сбрасывать нечего
            if (readError != 0 && servers.Length == 0) return null;
            if (setError != 0) return new System.ComponentModel.Win32Exception(setError).Message;
            if (readError != 0) return "не удалось проверить: " + new System.ComponentModel.Win32Exception(readError).Message;
            return "Windows оставила " + (now.Length > 0 ? now : "автоматический");
        }

        static int Call(Guid id, bool ipv6, string servers)
        {
            DNS_INTERFACE_SETTINGS s = new DNS_INTERFACE_SETTINGS();
            s.Version = DNS_INTERFACE_SETTINGS_VERSION1;
            s.Flags = DNS_SETTING_NAMESERVER | (ipv6 ? DNS_SETTING_IPV6 : 0);
            s.NameServer = Marshal.StringToHGlobalUni(servers);
            try { return SetInterfaceDnsSettings(id, ref s); }
            finally { Marshal.FreeHGlobal(s.NameServer); }
        }

        static int Read(Guid id, bool ipv6, out string servers)
        {
            servers = "";
            DNS_INTERFACE_SETTINGS s = new DNS_INTERFACE_SETTINGS();
            s.Version = DNS_INTERFACE_SETTINGS_VERSION1;
            s.Flags = DNS_SETTING_NAMESERVER | (ipv6 ? DNS_SETTING_IPV6 : 0);
            int error = GetInterfaceDnsSettings(id, ref s);
            if (error != 0) return error;
            if (s.NameServer != IntPtr.Zero) servers = Marshal.PtrToStringUni(s.NameServer) ?? "";
            FreeInterfaceDnsSettings(ref s);
            return 0;
        }

        static string Servers(List<IPAddress> addresses, AddressFamily family)
        {
            return string.Join(",", addresses.FindAll(ip => ip.AddressFamily == family).ConvertAll(ip => ip.ToString()));
        }

        // Windows хранит список через запятую, но может и через пробел
        static string Normalize(string servers)
        {
            List<string> list = new List<string>();
            foreach (string part in servers.Split(new[] { ',', ' ', ';' }, StringSplitOptions.RemoveEmptyEntries))
            {
                IPAddress ip;
                list.Add(IPAddress.TryParse(part, out ip) ? ip.ToString() : part);
            }
            return string.Join(",", list);
        }

        static List<Adapter> UpAdapters(List<string> diagnostics)
        {
            List<Adapter> result = new List<Adapter>();
            foreach (NetworkInterface ni in NetworkInterface.GetAllNetworkInterfaces())
            {
                if (ni.OperationalStatus != OperationalStatus.Up ||
                    ni.NetworkInterfaceType == NetworkInterfaceType.Loopback ||
                    ni.NetworkInterfaceType == NetworkInterfaceType.Tunnel)
                {
                    diagnostics.Add(ni.Name + " (" + ni.NetworkInterfaceType + ") | пропущен: "
                        + (ni.OperationalStatus != OperationalStatus.Up ? "состояние " + ni.OperationalStatus : "служебный интерфейс"));
                    continue;
                }
                if (ni.Name.IndexOf("Radmin VPN", StringComparison.OrdinalIgnoreCase) >= 0 ||
                    ni.Description.IndexOf("Radmin VPN", StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    diagnostics.Add(ni.Name + " | пропущен: адаптер Radmin VPN");
                    continue;
                }
                Guid id;
                if (!Guid.TryParse(ni.Id, out id))
                {
                    diagnostics.Add(ni.Name + " | пропущен: неизвестный идентификатор");
                    continue;
                }
                Adapter a = new Adapter();
                a.Name = ni.Name;
                a.Id = id;
                a.Type = ni.NetworkInterfaceType;
                a.Index = InterfaceIndex(ni);
                result.Add(a);
            }
            return result;
        }

        static int InterfaceIndex(NetworkInterface ni)
        {
            IPInterfaceProperties props = ni.GetIPProperties();
            try { if (ni.Supports(NetworkInterfaceComponent.IPv4)) return props.GetIPv4Properties().Index; }
            catch (NetworkInformationException) { }
            try { if (ni.Supports(NetworkInterfaceComponent.IPv6)) return props.GetIPv6Properties().Index; }
            catch (NetworkInformationException) { }
            return -1;
        }

        static Dictionary<int, string> DefaultRouteInterfaces()
        {
            IntPtr table;
            int error = GetIpForwardTable2(AF_UNSPEC, out table);
            if (error != 0) throw new System.ComponentModel.Win32Exception(error);
            var result = new Dictionary<int, string>();
            try
            {
                int count = Marshal.ReadInt32(table);
                for (int i = 0; i < count; i++)
                {
                    IntPtr row = new IntPtr(table.ToInt64() + RouteRowsOffset + (long)i * RouteRowSize);
                    if (Marshal.ReadByte(row, RoutePrefixLength) != 0) continue;
                    int index = Marshal.ReadInt32(row, RouteIfIndex);
                    AddressFamily family = (AddressFamily)Marshal.ReadInt16(row, RouteFamily);
                    string label = family == AddressFamily.InterNetwork ? "IPv4" : "IPv6";
                    string previous;
                    result[index] = result.TryGetValue(index, out previous) && previous != label ? "IPv4 и IPv6" : label;
                }
            }
            finally { FreeMibTable(table); }
            return result;
        }
    }

    // ── Канал связи ───────────────────────────────────────────────────────

    sealed class Server
    {
        readonly Engine engine;
        readonly DnsControl dns = new DnsControl();
        readonly ManualResetEvent stopping = new ManualResetEvent(false);
        Thread acceptThread;
        int nextClient;
        int activeClients;

        public Server(Engine engine) { this.engine = engine; }

        public void Start()
        {
            acceptThread = new Thread(AcceptLoop);
            acceptThread.IsBackground = true;
            acceptThread.Name = "pipe-accept";
            acceptThread.Start();
        }

        public void Stop()
        {
            stopping.Set();
            engine.Shutdown();
            dns.Shutdown();
        }

        static PipeSecurity Security()
        {
            PipeSecurity ps = new PipeSecurity();
            ps.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.NetworkSid, null),
                PipeAccessRights.FullControl, AccessControlType.Deny));
            ps.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.InteractiveSid, null),
                PipeAccessRights.ReadWrite | PipeAccessRights.Synchronize, AccessControlType.Allow));
            ps.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null),
                PipeAccessRights.FullControl, AccessControlType.Allow));
            ps.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null),
                PipeAccessRights.FullControl, AccessControlType.Allow));
            // Владелец процесса службы (LocalSystem; в --console — разработчик)
            // создаёт следующие экземпляры канала
            ps.AddAccessRule(new PipeAccessRule(WindowsIdentity.GetCurrent().User,
                PipeAccessRights.FullControl, AccessControlType.Allow));
            return ps;
        }

        void AcceptLoop()
        {
            while (!stopping.WaitOne(0))
            {
                NamedPipeServerStream pipe = null;
                try
                {
                    pipe = new NamedPipeServerStream(Const.PipeName, PipeDirection.InOut,
                        NamedPipeServerStream.MaxAllowedServerInstances, PipeTransmissionMode.Byte,
                        PipeOptions.Asynchronous, 65536, 65536, Security());
                    IAsyncResult ar = pipe.BeginWaitForConnection(null, null);
                    if (WaitHandle.WaitAny(new WaitHandle[] { ar.AsyncWaitHandle, stopping }) == 1)
                    {
                        pipe.Dispose();
                        return;
                    }
                    pipe.EndWaitForConnection(ar);
                    // FlowZap держит одно соединение (и ещё одно на время
                    // обновления) — больше этого предела нужно только сбойной программе
                    if (Interlocked.Increment(ref activeClients) > Const.MaxClients)
                    {
                        Interlocked.Decrement(ref activeClients);
                        pipe.Dispose();
                        pipe = null;
                        Log.Write("Канал: слишком много подключений — новое закрыто");
                        stopping.WaitOne(200);
                        continue;
                    }
                    int id = Interlocked.Increment(ref nextClient);
                    NamedPipeServerStream connected = pipe;
                    pipe = null;
                    Thread t = new Thread(delegate() { Serve(connected, id); });
                    t.IsBackground = true;
                    t.Name = "client-" + id;
                    t.Start();
                }
                catch (Exception e)
                {
                    if (pipe != null) pipe.Dispose();
                    Log.Write("Канал: " + e.Message);
                    stopping.WaitOne(1000);
                }
            }
        }

        void Serve(NamedPipeServerStream pipe, int client)
        {
            uint pid = 0;
            Native.GetNamedPipeClientProcessId(pipe.SafePipeHandle.DangerousGetHandle(), out pid);
            Log.Write("Подключился FlowZap, PID " + pid + " (клиент " + client + ")");
            JavaScriptSerializer json = new JavaScriptSerializer();
            json.MaxJsonLength = int.MaxValue;
            try
            {
                while (true)
                {
                    byte[] head = ReadExact(pipe, 4);
                    if (head == null) break;
                    int size = BitConverter.ToInt32(head, 0);
                    if (size <= 0 || size > Const.MaxMessageBytes) break;
                    byte[] body = ReadExact(pipe, size);
                    if (body == null) break;

                    Dictionary<string, object> reply;
                    try
                    {
                        Dictionary<string, object> request = json.DeserializeObject(Encoding.UTF8.GetString(body)) as Dictionary<string, object>;
                        if (request == null) throw new ArgumentException("Некорректный запрос");
                        reply = Handle(request, client, pipe, pid);
                    }
                    catch (Exception e)
                    {
                        reply = new Dictionary<string, object>();
                        reply["ok"] = false;
                        reply["error"] = e.Message;
                        if (!(e is ArgumentException || e is InvalidOperationException))
                            Log.Write("Ошибка запроса: " + e);
                    }
                    byte[] data = Encoding.UTF8.GetBytes(json.Serialize(reply));
                    pipe.Write(BitConverter.GetBytes(data.Length), 0, 4);
                    pipe.Write(data, 0, data.Length);
                    pipe.Flush();
                }
            }
            catch (IOException) { }
            catch (Exception e) { Log.Write("Клиент " + client + ": " + e.Message); }
            finally
            {
                try { pipe.Dispose(); } catch (Exception) { }
                Interlocked.Decrement(ref activeClients);
                engine.ClientGone(client);
                dns.ClientGone(client);
                Log.Write("FlowZap отключился (клиент " + client + ")");
            }
        }

        Dictionary<string, object> Handle(Dictionary<string, object> request, int client, NamedPipeServerStream pipe, uint pid)
        {
            string op = request.ContainsKey("op") ? request["op"] as string : null;
            long since = request.ContainsKey("since") ? Convert.ToInt64(request["since"]) : -1;
            switch (op)
            {
                case "hello":
                case "status":
                    return engine.Status(client, since);
                case "start":
                    return engine.Start(request, client);
                case "stop":
                    return engine.Stop(client);
                case "dns-set":
                    return dns.Set(request.ContainsKey("servers") ? request["servers"] as object[] : null, client);
                case "dns-reset":
                    return dns.Reset(null);
                case "engine-update":
                    return EngineUpdater.Update(request.ContainsKey("tag") ? request["tag"] as string : null, engine);
                case "engine-rollback":
                    return engine.RollbackEngine(request.ContainsKey("expected") ? request["expected"] as string : null,
                                                 request.ContainsKey("previous") ? request["previous"] as string : null);
                case "app-update":
                    return AppUpdate.Begin(request, pipe, pid);
                default:
                    throw new ArgumentException("Неизвестная команда: " + op);
            }
        }

        static byte[] ReadExact(Stream s, int size)
        {
            byte[] buffer = new byte[size];
            int got = 0;
            while (got < size)
            {
                int n = s.Read(buffer, got, size - got);
                if (n <= 0) return null;
                got += n;
            }
            return buffer;
        }
    }

    sealed class Host : ServiceBase
    {
        Server server;

        public Host()
        {
            ServiceName = Const.ServiceName;
            CanStop = true;
            CanShutdown = true;
            AutoLog = false;
        }

        protected override void OnStart(string[] args)
        {
            server = new Server(new Engine());
            server.Start();
            Log.Write("Служба запущена, версия " + Const.Version);
        }

        protected override void OnStop()
        {
            if (server != null) server.Stop();
            Log.Write("Служба остановлена");
        }

        protected override void OnShutdown()
        {
            OnStop();
        }
    }

    // ── Установка / удаление (запускается с правами администратора) ──────

    static class Installer
    {
        // Службой можно управлять: система и администраторы — полностью,
        // вошедшие пользователи — только смотреть состояние и запускать её
        // (если остановлена), но не менять и не удалять.
        const string ServiceSddl =
            "D:(A;;CCLCSWRPWPDTLOCRRC;;;SY)(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)(A;;CCLCSWLOCRRCRP;;;IU)(A;;CCLCSWLOCRRC;;;SU)";

        public const int Ok = 0, NotAdmin = 2, Failed = 4;

        static bool IsAdmin()
        {
            return new WindowsPrincipal(WindowsIdentity.GetCurrent()).IsInRole(WindowsBuiltInRole.Administrator);
        }

        public static int Install(string source, string coreVersion)
        {
            Paths.Root = Paths.DefaultRoot();
            if (!IsAdmin()) return NotAdmin;
            try
            {
                // winws берём из zapret FlowZap, если он уже скачан. Нет — служба
                // всё равно ставится (DNS работает), winws появится с zapret.
                source = string.IsNullOrEmpty(source) ? "" : Path.GetFullPath(source);
                bool haveEngine = source.Length > 0 && !Const.IsZapret2(coreVersion ?? "");
                foreach (string f in Const.EngineFiles)
                    if (haveEngine && !File.Exists(Path.Combine(source, f))) haveEngine = false;

                StopService();
                SecureTree();

                string self = Assembly.GetExecutingAssembly().Location;
                if (!string.Equals(Path.GetFullPath(self), Paths.Exe, StringComparison.OrdinalIgnoreCase))
                    CopyWithRetry(self, Paths.Exe);
                // winws у уже установленной службы не трогаем: им управляет сама
                // служба (engine-update), а WinDivert64.sys может быть занят
                // загруженным драйвером — перезапись обрывала обновление службы.
                bool engineInstalled = File.Exists(Path.Combine(Paths.Engine, "winws.exe")) ||
                                       File.Exists(Path.Combine(Paths.Engine, "winws2.exe"));
                if (haveEngine && !engineInstalled)
                {
                    try
                    {
                        foreach (string f in Const.EngineFiles)
                            CopyWithRetry(Path.Combine(source, f), Path.Combine(Paths.Engine, f));
                        // Копия из папки пользователя, sha256 не сверялся: версия с
                        // пометкой не совпадёт с zapret FlowZap, и перед первым
                        // запуском служба скачает проверенный winws той же версии
                        // (не вышло — работает с копией, как раньше)
                        File.WriteAllText(Path.Combine(Paths.Engine, "version.txt"),
                            string.IsNullOrEmpty(coreVersion) ? "" : coreVersion + " (копия)");
                    }
                    catch (Exception e)
                    {
                        // Не беда: служба сама докачает winws перед первым запуском
                        Log.Append("install.log", "winws не скопирован (" + e.Message + ") — служба скачает его сама");
                    }
                }
                else if (!haveEngine && !engineInstalled)
                    Log.Append("install.log", "zapret ещё не скачан — служба ставится без winws");

                string bin = Native.Quote(Paths.Exe) + " --service";
                if (ServiceExists())
                    Sc("config", Const.ServiceName, "binPath=", bin, "start=", "auto", "obj=", "LocalSystem", "DisplayName=", Const.DisplayName);
                else
                    Sc("create", Const.ServiceName, "binPath=", bin, "start=", "auto", "obj=", "LocalSystem", "DisplayName=", Const.DisplayName);
                Sc("description", Const.ServiceName,
                    "Фоновая служба FlowZap: запускает обход блокировок (winws) по командам FlowZap. Сама ничего не делает.");
                Sc("failure", Const.ServiceName, "reset=", "86400", "actions=", "restart/5000/restart/10000/none/0");
                Sc("sdset", Const.ServiceName, ServiceSddl);
                Sc("start", Const.ServiceName);
                WaitStatus(ServiceControllerStatus.Running, 20);
                RemoveLegacyTask();
                Log.Append("install.log", "Установлена служба " + Const.Version + ", zapret " + coreVersion);
                return Ok;
            }
            catch (Exception e)
            {
                Log.Append("install.log", "Ошибка установки: " + e.Message);
                return Failed;
            }
        }

        public static int Uninstall()
        {
            Paths.Root = Paths.DefaultRoot();
            if (!IsAdmin()) return NotAdmin;
            try
            {
                StopService();
                if (ServiceExists()) Sc("delete", Const.ServiceName);
                // Драйвер WinDivert держит WinDivert64.sys из папки службы
                TrySc("stop", "WinDivert");
                TrySc("stop", "WinDivert14");
                DeleteTree(Paths.Root);
                string parent = Path.GetDirectoryName(Paths.Root);
                if (Directory.Exists(parent) && Directory.GetFileSystemEntries(parent).Length == 0)
                    Directory.Delete(parent);
                return Ok;
            }
            catch (Exception e)
            {
                Log.Append("install.log", "Ошибка удаления: " + e.Message);
                return Failed;
            }
        }

        // Задача Планировщика «FlowZap» от версий до 1.0 запускала FlowZap от
        // администратора. Без прав её не удалить — поэтому здесь; автозапуск
        // FlowZap после установки переносит в реестр пользователя.
        static void RemoveLegacyTask()
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "schtasks.exe"),
                    "/Delete /TN FlowZap /F");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                using (Process p = Process.Start(psi))
                {
                    p.WaitForExit(15000);
                    if (p.ExitCode == 0) Log.Append("install.log", "Удалена старая задача автозапуска FlowZap");
                }
            }
            catch (Exception) { }
        }

        static bool ServiceExists()
        {
            foreach (ServiceController s in ServiceController.GetServices())
            {
                using (s)
                {
                    if (string.Equals(s.ServiceName, Const.ServiceName, StringComparison.OrdinalIgnoreCase)) return true;
                }
            }
            return false;
        }

        static void StopService()
        {
            if (!ServiceExists()) return;
            using (ServiceController s = new ServiceController(Const.ServiceName))
            {
                if (s.Status != ServiceControllerStatus.Stopped && s.Status != ServiceControllerStatus.StopPending)
                    s.Stop();
                s.WaitForStatus(ServiceControllerStatus.Stopped, TimeSpan.FromSeconds(30));
            }
            // Процесс службы мог ещё не выйти — ждём, иначе exe не перезаписать
            foreach (Process p in Process.GetProcessesByName("FlowZapService"))
            {
                try
                {
                    if (p.Id != Process.GetCurrentProcess().Id) p.WaitForExit(10000);
                }
                catch (Exception) { }
                finally { p.Dispose(); }
            }
        }

        static void WaitStatus(ServiceControllerStatus status, int seconds)
        {
            using (ServiceController s = new ServiceController(Const.ServiceName))
                s.WaitForStatus(status, TimeSpan.FromSeconds(seconds));
        }

        // Program Files\FlowZap и вложенные: система и администраторы — всё,
        // пользователи — только чтение. run\ (файлы пресета и всё, что пишет
        // winws) — без пользователей. Без ссылок/junction на пути.
        static void SecureTree()
        {
            string parent = Path.GetDirectoryName(Paths.Root);
            foreach (string dir in new[] { parent, Paths.Root, Paths.Engine, Paths.Logs })
                SecureDirectory(dir, true);
            SecureDirectory(Paths.Run, false);
        }

        public static void SecureDirectory(string path, bool usersRead)
        {
            CheckNoReparse(path);
            DirectorySecurity acl = new DirectorySecurity();
            acl.SetAccessRuleProtection(true, false);
            acl.SetOwner(new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null));
            InheritanceFlags inherit = InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit;
            foreach (WellKnownSidType sid in new[] { WellKnownSidType.LocalSystemSid, WellKnownSidType.BuiltinAdministratorsSid })
                acl.AddAccessRule(new FileSystemAccessRule(new SecurityIdentifier(sid, null), FileSystemRights.FullControl,
                    inherit, PropagationFlags.None, AccessControlType.Allow));
            if (usersRead)
                acl.AddAccessRule(new FileSystemAccessRule(new SecurityIdentifier(WellKnownSidType.BuiltinUsersSid, null),
                    FileSystemRights.ReadAndExecute, inherit, PropagationFlags.None, AccessControlType.Allow));
            if (Directory.Exists(path)) Directory.SetAccessControl(path, acl);
            else Directory.CreateDirectory(path, acl);
        }

        public static void CheckNoReparse(string path)
        {
            for (DirectoryInfo dir = new DirectoryInfo(path); dir != null; dir = dir.Parent)
                if (dir.Exists && (dir.Attributes & FileAttributes.ReparsePoint) != 0)
                    throw new IOException("Папка службы не должна быть ссылкой: " + dir.FullName);
        }

        static void CopyWithRetry(string from, string to)
        {
            for (int i = 0; ; i++)
            {
                try { File.Copy(from, to, true); return; }
                catch (IOException)
                {
                    if (i >= 20) throw;
                    Thread.Sleep(300);
                }
            }
        }

        public static void DeleteTree(string path)
        {
            if (!Directory.Exists(path)) return;
            CheckNoReparse(path);
            foreach (string f in Directory.GetFiles(path, "*", SearchOption.AllDirectories))
            {
                bool deleted = false;
                for (int i = 0; i < 10 && !deleted; i++)
                {
                    try { File.SetAttributes(f, FileAttributes.Normal); File.Delete(f); deleted = true; }
                    catch (Exception) { Thread.Sleep(300); }
                }
                if (!deleted) Native.MoveFileEx(f, null, Native.MOVEFILE_DELAY_UNTIL_REBOOT);
            }
            try { Directory.Delete(path, true); }
            catch (Exception) { Native.MoveFileEx(path, null, Native.MOVEFILE_DELAY_UNTIL_REBOOT); }
        }

        static void Sc(params string[] args)
        {
            int code = RunSc(args);
            if (code != 0) throw new IOException("sc " + args[0] + " — код " + code);
        }

        public static void TrySc(params string[] args)
        {
            try { RunSc(args); } catch (Exception) { }
        }

        static int RunSc(string[] args)
        {
            StringBuilder line = new StringBuilder();
            foreach (string a in args) { if (line.Length > 0) line.Append(' '); line.Append(Native.Quote(a)); }
            ProcessStartInfo psi = new ProcessStartInfo(
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "sc.exe"), line.ToString());
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            using (Process p = Process.Start(psi))
            {
                if (!p.WaitForExit(30000)) throw new IOException("sc " + args[0] + " не ответил");
                return p.ExitCode;
            }
        }
    }

    static class Program
    {
        static int Main(string[] args)
        {
            // Без системных окон ошибок («не найден DLL», «приложение не
            // подходит», падение): у службы они в невидимом сеансе 0, закрыть
            // их некому — запуск winws висел бы. Режим наследует и сам winws.
            Native.SetErrorMode(Native.SEM_FAILCRITICALERRORS | Native.SEM_NOGPFAULTERRORBOX | Native.SEM_NOOPENFILEERRORBOX);
            string mode = args.Length > 0 ? args[0] : "";
            if (mode == "--dns-direct")
            {
                Paths.Root = Paths.DefaultRoot();
                Console.OutputEncoding = new UTF8Encoding(false);
                DnsControl dns = new DnsControl();
                try
                {
                    var reply = args.Length == 1 ? dns.Reset(null) : dns.Set(args[1].Split(','), 1);
                    Console.WriteLine(new JavaScriptSerializer().Serialize(reply));
                    return 0;
                }
                catch (Exception e) { Console.Error.WriteLine(e.Message); return 1; }
            }
            if (mode == "--service")
            {
                Paths.Root = Paths.DefaultRoot();
                ServiceBase.Run(new Host());
                return 0;
            }
            if (mode == "--install")
                return Installer.Install(args.Length >= 2 ? args[1] : "", args.Length >= 3 ? args[2] : "");
            if (mode == "--uninstall")
                return Installer.Uninstall();
            if (mode == "--version")
            {
                Console.WriteLine(Const.Version);
                return 0;
            }
            if (mode == "--console" && args.Length >= 3)
            {
                // Разработка: служба в обычном процессе, со своей папкой и каналом
                Paths.Root = Path.GetFullPath(args[1]);
                Const.PipeName = args[2];
                Const.ConsoleMode = true;
                Server server = new Server(new Engine());
                server.Start();
                Console.WriteLine("FlowZap Service " + Const.Version + " (console): \\\\.\\pipe\\" + Const.PipeName);
                new ManualResetEvent(false).WaitOne();
                return 0;
            }
            Console.WriteLine("FlowZap Service " + Const.Version + ". Устанавливается из FlowZap (Настройки → Фоновая служба).");
            return 1;
        }
    }
}
