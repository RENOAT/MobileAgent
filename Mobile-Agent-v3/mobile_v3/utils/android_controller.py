import os
import time
import subprocess
import shlex
from .controller import Controller

class AndroidController(Controller):
    def __init__(self, adb_path):
        # Support both:
        # 1) pure binary path: /path/to/adb
        # 2) full command with selector: "adb -s emulator-5554"
        self.adb_cmd = shlex.split(adb_path)
        if not self.adb_cmd:
            raise ValueError("adb_path is empty")

    def _run_adb(self, args):
        cmd = self.adb_cmd + args
        return subprocess.run(cmd, capture_output=True, text=True)

    def get_screenshot(self, save_path):
        result = self._run_adb(["shell", "rm", "/sdcard/screenshot.png"])
        if result.returncode != 0:
            print(f"[ADB] rm screenshot failed: {result.stderr.strip()}")
        time.sleep(0.5)
        result = self._run_adb(["shell", "screencap", "-p", "/sdcard/screenshot.png"])
        if result.returncode != 0:
            print(f"[ADB] screencap failed: {result.stderr.strip()}")
            return False
        time.sleep(0.5)
        result = self._run_adb(["pull", "/sdcard/screenshot.png", save_path])
        if result.returncode != 0:
            print(f"[ADB] pull screenshot failed: {result.stderr.strip()}")
            return False
        
        if not os.path.exists(save_path):
            return False
        else:
            return True

    def tap(self, x, y):
        self._run_adb(["shell", "input", "tap", str(x), str(y)])

    def type(self, text):
        text = text.replace("\\n", "_").replace("\n", "_")
        for char in text:
            if char == ' ':
                self._run_adb(["shell", "input", "text", "%s"])
            elif char == '_':
                self._run_adb(["shell", "input", "keyevent", "66"])
            elif 'a' <= char <= 'z' or 'A' <= char <= 'Z' or char.isdigit():
                self._run_adb(["shell", "input", "text", char])
            elif char in '-.,!?@\'°/:;()':
                self._run_adb(["shell", "input", "text", char])
            else:
                self._run_adb(["shell", "am", "broadcast", "-a", "ADB_INPUT_TEXT", "--es", "msg", char])

    def slide(self, x1, y1, x2, y2):
        self._run_adb(["shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), "500"])

    def back(self):
        self._run_adb(["shell", "input", "keyevent", "4"])

    def home(self):
        self._run_adb(["shell", "am", "start", "-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME"])
