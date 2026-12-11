r"""eform 本機啟動器（只用 Python 標準函式庫）

三種用法：
  1. Chrome 插件透過 Native Messaging 呼叫（launcher_host.bat → 這個檔案，不帶參數）
       {"action": "start"}   沒開的服務開起來（已經開著的不重複開）
       {"action": "stop"}    關掉三個服務
       {"action": "status"}  回報三個服務的狀態
       {"action": "wipe"}    清除所有資料（小視窗的「清除所有資料」）：前置處理與辨識結果（eform-data\jobs）、
                             桌面\eform-test 的附件備份、logs\ 的服務記錄
     只有插件 ID 符合的插件能呼叫（install_launcher.bat 登記時寫在 org.eform.review.launcher.json）
  2. --supervise：服務視窗。開一個最小化的視窗，在裡面跑三個 bat
     - 三個服務的訊息各自直接寫進 logs\prep.log、engine.log、hwr.log；視窗只是讀這三個檔顯示出來，
       每行前面標 [前置處理]、[模型]、[手寫辨識]。視窗程式就算出錯，服務也照常執行（不再經過視窗轉印）
     - 狀態用 state\ 裡「只建立一次、不再改寫」的標記檔記錄（結果頁的服務狀態列只看檔案在不在）：
         supervisor-<PID>.pid      服務視窗開著
         <服務>-<時間>.started      開了這個服務
         <服務>-<時間>.exited       這個服務結束了（內容是結束代碼）
         start-<時間>.req           插件要求補開沒開的服務
       以前每 2 秒改名蓋掉 services.json，Windows 上剛好有別的程式在讀就會「存取被拒」，讓視窗程式當掉
  3. --install <插件 ID>：install_launcher.bat 呼叫，產生登記檔並寫進登錄檔（HKCU，Chrome 和 Edge）
     中文訊息由這裡印：bat 檔裡有中文時，cmd.exe 在 chcp 65001 之後會讀錯位置，把半行字當成指令執行
"""
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                      # eform-v11
STATE = os.path.join(HERE, "state")
LOGS = os.path.join(HERE, "logs")
LOG_MAX = 5 * 1024 * 1024                         # 記錄檔超過 5 MB：下次開視窗時改名成 .old，重新開始
HOST_NAME = "org.eform.review.launcher"

# (代號, 顯示名稱, bat, 連接埠)
SERVICES = [
    ("prep", "前置處理", os.path.join(ROOT, "eform-prep-server", "start_prep_server.bat"), 8777),
    ("engine", "模型", os.path.join(ROOT, "eform-hwr", "server", "start_llama.bat"), 8080),
    ("hwr", "手寫辨識", os.path.join(ROOT, "eform-hwr", "server", "start_hwr.bat"), 8778),
]

IS_WIN = os.name == "nt"
CREATE_NEW_CONSOLE = 0x00000010
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
CREATE_NO_WINDOW = 0x08000000


# ────────────────────────── 共用 ──────────────────────────
def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False


def stamp() -> str:
    return f"{int(time.time() * 1000):015d}"     # 補零：檔名照字母排序就是照時間排序


def state_files(prefix: str = "", suffix: str = "") -> list:
    try:
        return sorted(n for n in os.listdir(STATE) if n.startswith(prefix) and n.endswith(suffix))
    except OSError:
        return []


def new_file(name: str, text: str = ""):
    r"""在 state\ 建立一個新的標記檔（每次都是新檔名，不會改寫或蓋掉別人可能正在看的檔案）"""
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, name), "w", encoding="utf-8") as fp:
        fp.write(text)


def try_remove(path: str):
    try:
        os.remove(path)
    except OSError:                                      # 正被別的程式開著（Windows）、已經不在：下次再清
        pass


def pid_alive(pid) -> bool:
    if not pid:
        return False
    if IS_WIN:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))      # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259           # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def supervisor_pids() -> list:
    r"""還開著的服務視窗（照 state\supervisor-<PID>.pid 找）"""
    out = []
    for n in state_files("supervisor-", ".pid"):
        try:
            pid = int(n[len("supervisor-"):-len(".pid")])
        except ValueError:
            continue
        if pid_alive(pid):
            out.append(pid)
    return out


def supervisor_alive() -> bool:
    return bool(supervisor_pids())


def hidden(cmd: list) -> str:
    """執行指令、不跳視窗，回傳輸出"""
    flags = CREATE_NO_WINDOW if IS_WIN else 0
    try:
        out = subprocess.run(cmd, capture_output=True, creationflags=flags, timeout=20)
        return out.stdout.decode("mbcs" if IS_WIN else "utf-8", errors="replace")
    except Exception:  # noqa
        return ""


# ────────────────────────── 啟動 ──────────────────────────
def spawn_supervisor():
    """開服務視窗（最小化、不搶焦點）。盡量和 Chrome 脫鉤：Chrome 關掉時服務不會跟著被關"""
    args = [sys.executable, "-u", os.path.abspath(__file__), "--supervise"]
    if not IS_WIN:
        subprocess.Popen(args, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 7                                   # SW_SHOWMINNOACTIVE
    base = CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP          # close_fds 預設 True：不繼承 Chrome 的輸出管道，Chrome 才不會一直等
    try:
        subprocess.Popen(args, creationflags=base | CREATE_BREAKAWAY_FROM_JOB, startupinfo=si, cwd=HERE)
    except OSError:                                      # 不允許脫鉤：照樣開，只是 Chrome 關掉時可能一起關
        subprocess.Popen(args, creationflags=base, startupinfo=si, cwd=HERE)


def do_start() -> dict:
    missing = [s for s in SERVICES if not port_open(s[3])]
    if not missing:
        return {"ok": True, "already": True}
    for key, label, bat, _ in missing:
        if not os.path.exists(bat):
            return {"ok": False, "error": f"找不到 {os.path.relpath(bat, ROOT)}"}
    if supervisor_alive():                               # 服務視窗已經開著：請它補開沒開的
        new_file(f"start-{stamp()}.req")
        return {"ok": True, "requested": [m[0] for m in missing]}
    spawn_supervisor()
    return {"ok": True, "started": [m[0] for m in missing]}


# ────────────────────────── 關閉 ──────────────────────────
def listening_pids(ports) -> dict:
    """連接埠 → 正在聽這個埠的程式 PID（Windows 用 netstat）"""
    found = {}
    for line in hidden(["netstat", "-ano", "-p", "TCP"]).splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[3].upper() == "LISTENING":
            try:
                port = int(parts[1].rsplit(":", 1)[1])
            except (IndexError, ValueError):
                continue
            if port in ports:
                found[port] = int(parts[4])
    return found


def parents() -> dict:
    """PID → (父 PID, 程式名稱)"""
    if not IS_WIN:
        return {}
    import ctypes
    from ctypes import wintypes

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]
    k = ctypes.windll.kernel32
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k.CreateToolhelp32Snapshot(0x2, 0)
    out = {}
    e = PE()
    e.dwSize = ctypes.sizeof(PE)
    ok = k.Process32FirstW(snap, ctypes.byref(e))
    while ok:
        out[e.th32ProcessID] = (e.th32ParentProcessID, e.szExeFile.lower())
        ok = k.Process32NextW(snap, ctypes.byref(e))
    k.CloseHandle(snap)
    return out


def kill_tree(pid: int):
    if IS_WIN:
        hidden(["taskkill", "/PID", str(pid), "/T", "/F"])
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def do_stop() -> dict:
    stopped = [s[0] for s in SERVICES if port_open(s[3])]
    for pid in supervisor_pids():                        # 服務視窗連同裡面的三個服務一起關
        kill_tree(pid)
    # 手動雙擊 bat 開的服務：照連接埠找；它的父程式是 bat 的視窗（cmd.exe）就連視窗一起關
    procs = parents()
    for port, pid in listening_pids({s[3] for s in SERVICES}).items():
        ppid, _ = procs.get(pid, (0, ""))
        kill_tree(ppid if procs.get(ppid, (0, ""))[1] == "cmd.exe" else pid)
    time.sleep(0.5)
    still = [s[1] for s in SERVICES if port_open(s[3])]
    if still:
        return {"ok": False, "error": "、".join(still) + "服務沒有關掉", "stopped": stopped}
    return {"ok": True, "stopped": stopped}


# ────────────────────────── 清除所有資料 ──────────────────────────
def data_dir() -> str:
    """和前置處理服務（prep.py 的 data_dir）同一個位置"""
    return os.environ.get("EFORM_DATA") or os.path.join(os.path.expanduser("~"), "eform-data")


def desktop_dir() -> str:
    """Windows 的「桌面」實際位置（和 prep.py 的 desktop_dir 相同）"""
    if IS_WIN:
        try:
            import ctypes
            import uuid

            class GUID(ctypes.Structure):
                _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]
            g = GUID()
            ctypes.memmove(ctypes.byref(g), uuid.UUID("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}").bytes_le, 16)   # FOLDERID_Desktop
            p = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) == 0:
                path = p.value
                ctypes.windll.ole32.CoTaskMemFree(p)
                if path:
                    return path
        except Exception:  # noqa
            pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


def backup_dir() -> str:
    """附件備份（和 prep.py 的 backup_dir 相同）"""
    return os.environ.get("EFORM_BACKUP") or os.path.join(desktop_dir(), "eform-test")


def clear_children(folder: str) -> tuple:
    """刪掉資料夾裡的每一個項目（資料夾本身留著）；回傳（刪掉幾個, 有幾個檔案正在使用中刪不掉）"""
    done = busy = 0
    try:
        names = os.listdir(folder)
    except OSError:
        return 0, 0
    for n in names:
        p = os.path.join(folder, n)
        failed = []
        if os.path.isdir(p):
            shutil.rmtree(p, onerror=lambda f, path, e: failed.append(path))
        else:
            try:
                os.remove(p)
            except OSError:
                failed.append(p)
        busy += len(failed)
        done += 0 if os.path.exists(p) else 1
    return done, busy


def do_wipe() -> dict:
    jobs, busy1 = clear_children(os.path.join(data_dir(), "jobs"))
    backups, busy2 = clear_children(backup_dir())
    # 服務記錄：服務開著時記錄檔正在使用，刪不掉就清空內容
    for n in (os.listdir(LOGS) if os.path.isdir(LOGS) else []):
        p = os.path.join(LOGS, n)
        try:
            os.remove(p)
        except OSError:
            try:
                open(p, "wb").close()
            except OSError:
                pass
    msg = f"已清除 {jobs} 批前置處理與辨識結果、{backups} 次附件備份、處理紀錄和服務記錄。"
    if busy1 or busy2:
        msg += f"有 {busy1 + busy2} 個檔案正在使用中沒刪掉，請按「關閉服務」後再按一次。"
    return {"ok": True, "jobs": jobs, "backups": backups, "busy": busy1 + busy2, "message": msg}


def service_state(key: str, port: int) -> str:
    r"""ok：連得上；starting：服務視窗開了它、還在載入；failed：服務視窗開了它，但它已經結束（啟動失敗）；down：沒開
    看 state\ 的標記檔（和 hwr_server.py 的 launcher_state 一樣）：最新一次 .started 有對應的 .exited → 啟動失敗
    按「關閉服務」是整個服務視窗一起關，不會留下 .exited → 算成沒開，不會誤報失敗；下次啟動時標記檔會清掉"""
    if port_open(port):
        return "ok"
    runs = [n[:-len(".started")] for n in state_files(key + "-", ".started")]
    if runs:
        if runs[-1] + ".exited" in state_files(key + "-", ".exited"):
            return "failed"
        if supervisor_alive():
            return "starting"
    return "down"


def do_status() -> dict:
    return {"ok": True, "services": {s[0]: port_open(s[3]) for s in SERVICES}, "window": supervisor_alive(),
            "state": {s[0]: service_state(s[0], s[3]) for s in SERVICES}}


# ────────────────────────── Native Messaging ──────────────────────────
def native_host():
    if IS_WIN:
        import msvcrt
        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
    raw = sys.stdin.buffer.read(4)
    if len(raw) < 4:
        return
    n = struct.unpack("<I", raw)[0]
    try:
        msg = json.loads(sys.stdin.buffer.read(n).decode("utf-8"))
        action = msg.get("action")
        res = do_start() if action == "start" else do_stop() if action == "stop" else do_status() if action == "status" \
            else do_wipe() if action == "wipe" else {"ok": False, "error": f"未知的動作：{action}"}
    except Exception as e:  # noqa
        res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    out = json.dumps(res, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(out)) + out)
    sys.stdout.buffer.flush()


# ────────────────────────── 服務視窗 ──────────────────────────
def supervise():
    if IS_WIN:
        os.system("chcp 65001 >nul")
        os.system("title eform 服務（請勿關閉；要關閉請按插件小視窗的「關閉服務」）")
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa
        pass
    os.makedirs(STATE, exist_ok=True)
    os.makedirs(LOGS, exist_ok=True)
    label_of = {k: label for k, label, _, _ in SERVICES}
    procs = {}       # 代號 → {"p": Popen, "run": 標記檔名（不含副檔名）, "done": 已經寫過 .exited}

    def say(label, text):
        try:
            print(f"[{label}] {text}", flush=True)
        except Exception:  # noqa  顯示失敗不影響服務
            pass

    # 清掉上次留下的標記檔（正被別的程式開著的刪不掉就留著，不影響判斷：只看最新的那一組）
    for n in state_files():
        if n.endswith((".started", ".exited", ".req")) or (n.startswith("supervisor-") and n.endswith(".pid")):
            if not (n.startswith("supervisor-") and n != f"supervisor-{os.getpid()}.pid" and n[len("supervisor-"):-4].isdigit()
                    and pid_alive(int(n[len("supervisor-"):-4]))):
                try_remove(os.path.join(STATE, n))
    for key in label_of:                                 # 記錄檔太大就換一個新的
        path = os.path.join(LOGS, key + ".log")
        try:
            if os.path.getsize(path) > LOG_MAX:
                os.replace(path, path + ".old")
        except OSError:
            pass
    new_file(f"supervisor-{os.getpid()}.pid")

    # 視窗只負責「讀記錄檔、顯示出來」：從現在的檔尾開始讀，不重印以前的內容
    offsets = {}
    for key in label_of:
        try:
            offsets[key] = os.path.getsize(os.path.join(LOGS, key + ".log"))
        except OSError:
            offsets[key] = 0
    partial = {k: b"" for k in label_of}

    def show_logs():
        for key, label in label_of.items():
            path = os.path.join(LOGS, key + ".log")
            try:
                size = os.path.getsize(path)
                if size < offsets[key]:                  # 檔案被換新了：從頭讀
                    offsets[key] = 0
                if size == offsets[key]:
                    continue
                with open(path, "rb") as fp:
                    fp.seek(offsets[key])
                    data = fp.read(size - offsets[key])
                offsets[key] += len(data)
            except OSError:
                continue
            lines = (partial[key] + data).split(b"\n")
            partial[key] = lines.pop()                   # 最後一段還沒換行：等下次湊齊再印
            for line in lines:
                try:
                    text = line.decode("utf-8")
                except UnicodeDecodeError:
                    text = line.decode("cp950", errors="replace")
                say(label, text.rstrip("\r"))

    def start_missing():
        for key, label, bat, port in SERVICES:
            cur = procs.get(key)
            if port_open(port) or (cur and cur["p"].poll() is None):
                continue
            env = dict(os.environ, EFORM_LAUNCHER="1", PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
            say(label, f"啟動 {os.path.relpath(bat, ROOT)}（訊息也存在 launcher\\logs\\{key}.log）")
            log = open(os.path.join(LOGS, key + ".log"), "ab")
            log.write(f"\r\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 啟動 {os.path.basename(bat)} =====\r\n".encode("utf-8"))
            log.flush()
            # 服務的輸出直接寫進記錄檔（不經過這個視窗）：視窗程式就算出錯，服務也照常執行
            p = subprocess.Popen(["cmd", "/c", bat] if IS_WIN else ["sh", bat], cwd=os.path.dirname(bat), env=env,
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            log.close()                                  # 服務自己持有記錄檔；這裡的那一份可以關掉
            run = f"{key}-{stamp()}"
            new_file(run + ".started")
            procs[key] = {"p": p, "run": run, "done": False}

    def check_exited():
        for key, v in procs.items():
            code = v["p"].poll()
            if code is not None and not v["done"]:
                v["done"] = True
                new_file(v["run"] + ".exited", str(code))
                say(label_of[key], f"（已結束，代碼 {code}）")

    print("這個視窗執行 eform 的三個本機服務；關掉這個視窗，三個服務也會一起關掉。", flush=True)
    print(f"服務的訊息同時存在 {LOGS}", flush=True)
    start_missing()
    idle_since = None
    while True:
        try:                                             # 任何一步出錯都只印一行，不讓這個視窗程式結束
            reqs = state_files("start-", ".req")
            if reqs:
                for n in reqs:
                    try_remove(os.path.join(STATE, n))
                start_missing()
            show_logs()
            check_exited()
            alive = any(v["p"].poll() is None for v in procs.values())
            idle_since = None if alive else (idle_since or time.time())
            if idle_since and time.time() - idle_since > 5:   # 三個都結束了（例如啟動失敗）：留下標記讓結果頁知道，再關掉視窗
                show_logs()
                print("三個服務都已結束，這個視窗 10 秒後關閉。", flush=True)
                time.sleep(10)
                try_remove(os.path.join(STATE, f"supervisor-{os.getpid()}.pid"))
                return
        except Exception as e:  # noqa
            say("服務視窗", f"⚠ {type(e).__name__}: {e}（不影響服務，繼續執行）")
        time.sleep(0.5)


# ────────────────────────── 產生登記檔 ──────────────────────────
def write_manifest(path, host_bat, ext_id):
    obj = {"name": HOST_NAME, "description": "eform 本機啟動器（開關前置處理、模型、手寫辨識三個服務）",
           "path": os.path.abspath(host_bat), "type": "stdio", "allowed_origins": [f"chrome-extension://{ext_id}/"]}
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(obj, fp, ensure_ascii=False, indent=2)


def install(ext_id) -> int:
    path = os.path.join(HERE, HOST_NAME + ".json")
    write_manifest(path, os.path.join(HERE, "launcher_host.bat"), ext_id)
    for browser in (r"Google\Chrome", r"Microsoft\Edge"):
        key = rf"HKCU\Software\{browser}\NativeMessagingHosts\{HOST_NAME}"
        r = subprocess.run(["reg", "add", key, "/ve", "/t", "REG_SZ", "/d", path, "/f"], capture_output=True)
        if r.returncode != 0 and "Chrome" in browser:
            print("[錯誤] 寫入登錄檔失敗，原因如下：")
            print(r.stderr.decode("mbcs", errors="replace") if IS_WIN else r.stderr)
            return 1
    print("[完成] 啟動器已安裝。")
    print("       插件按「一鍵下載並前置處理」時，會自動開啟前置處理、模型、手寫辨識三個服務。")
    print("       如果 Chrome 已經開著，請在「擴充功能」頁按插件的重新載入。")
    return 0


if __name__ == "__main__":
    if "--supervise" in sys.argv:
        supervise()
    elif "--install" in sys.argv:
        sys.exit(install(sys.argv[sys.argv.index("--install") + 1]))
    elif "--write-manifest" in sys.argv:
        i = sys.argv.index("--write-manifest")
        write_manifest(*sys.argv[i + 1:i + 4])
    else:
        native_host()
