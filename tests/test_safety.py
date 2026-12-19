import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from claudebuddy.safety import field_risk, file_risk, shell_risk, ui_risk  # noqa: E402

WS = r"C:\Users\x\Buddy"


class UiRisk(unittest.TestCase):
    def test_risky_buttons(self):
        for n in ["Send", "Delete", "Buy now", "Place order", "Uninstall", "Post", "Sign out", "שלח", "מחק",
                  "Empty Recycle Bin", "Reply all"]:
            self.assertEqual(ui_risk("btn", n)[0], "ask", n)

    def test_safe_buttons(self):
        for n in ["Personalization", "Background", "Open", "Settings", "Save", "Next", "Sender details",
                  "Postal code", "Resend code"]:
            self.assertEqual(ui_risk("btn", n)[0], "ok", n)

    def test_edit_named_send_is_not_click(self):
        self.assertEqual(ui_risk("edit", "Send to")[0], "ok")

    def test_model_flag(self):
        self.assertEqual(ui_risk("btn", "OK", model_says_risky=True)[0], "ask")

    def test_captcha(self):
        self.assertEqual(ui_risk("chk", "I'm not a robot")[0], "never")

    def test_fields(self):
        self.assertEqual(field_risk("Search", False)[0], "ok")
        self.assertEqual(field_risk("Anything", True)[0], "never")
        self.assertEqual(field_risk("Card number", False)[0], "never")
        self.assertEqual(field_risk("סיסמה", False)[0], "never")


class ShellRisk(unittest.TestCase):
    def test_readonly(self):
        for c in ["ls -la", "git status", "Get-ChildItem D:\\Coding", "dir && echo hi", "cat a.txt | grep x"]:
            self.assertEqual(shell_risk(c, WS, [])[0], "ok", c)

    def test_destructive_outside(self):
        for c in ["rm -rf D:/Coding/SomeProject", "Remove-Item C:\\Users\\x\\Documents\\a.txt",
                  "git push origin main", "reg add HKCU\\Software\\X", "Stop-Process -Name chrome",
                  "winget install vlc", "del D:\\important.txt", "Start-Process cmd -Verb RunAs"]:
            self.assertEqual(shell_risk(c, WS, [])[0], "ask", c)

    def test_never_changes_itself(self):
        from claudebuddy.safety import PROGRAM_DIR
        own = os.path.join(PROGRAM_DIR, "claudebuddy", "app.py")
        self.assertEqual(shell_risk(f'sed -i "s/a/b/" "{own}"', WS, [])[0], "never")
        self.assertEqual(file_risk("Edit", own, WS, [PROGRAM_DIR])[0], "never")    # even if allowed
        self.assertEqual(file_risk("Read", own, WS, [])[0], "ok")                  # reading is fine
        self.assertEqual(shell_risk(f'ls "{PROGRAM_DIR}"', WS, [])[0], "ok")

    @unittest.skipIf(sys.platform == "win32", "Linux paths")
    def test_linux_paths(self):
        ws = "/home/u/.config/ClaudeBuddy/workdir"
        self.assertEqual(shell_risk("rm -rf /home/u/Documents/x", ws, [])[0], "ask")
        self.assertEqual(shell_risk(f"rm {ws}/a.txt", ws, [])[0], "ok")
        self.assertEqual(shell_risk("echo hi > /home/u/notes.txt", ws, [])[0], "ask")
        self.assertEqual(shell_risk("echo hi > /home/u/notes.txt", ws, ["/home/u"])[0], "ok")
        self.assertEqual(file_risk("Write", "/home/u/a.txt", ws, [])[0], "ask")
        self.assertEqual(file_risk("Write", "~/a.txt", ws, [os.path.expanduser("~")])[0], "ok")

    @unittest.skipIf(sys.platform != "win32", "Windows paths")
    def test_destructive_inside_workspace_ok(self):
        self.assertEqual(shell_risk(f"Remove-Item {WS}\\list.txt", WS, [])[0], "ok")
        self.assertEqual(shell_risk(f"rm {WS}\\tmp\\a.txt", WS, [])[0], "ok")

    @unittest.skipIf(sys.platform != "win32", "Windows paths")
    def test_git_bash_paths(self):
        self.assertEqual(shell_risk("rm /c/Users/x/Buddy/a.txt", WS, [])[0], "ok")
        self.assertEqual(shell_risk("cp /c/Users/x/Buddy/a.txt /d/Coding/b.txt", WS, [])[0], "ask")
        self.assertEqual(shell_risk("cp /c/Users/x/Buddy/a.txt /d/Coding/b.txt", WS, ["D:\\Coding"])[0], "ok")

    def test_never(self):
        self.assertEqual(shell_risk("Set-MpPreference -DisableRealtimeMonitoring $true", WS, [])[0], "never")

    @unittest.skipIf(sys.platform != "win32", "Windows paths")
    def test_write_outside(self):
        self.assertEqual(shell_risk("echo hi > C:\\Windows\\x.txt", WS, [])[0], "ask")
        self.assertEqual(shell_risk(f"echo hi > {WS}\\x.txt", WS, [])[0], "ok")

    @unittest.skipIf(sys.platform != "win32", "Windows paths")
    def test_files(self):
        self.assertEqual(file_risk("Write", WS + "\\a.txt", WS, [])[0], "ok")
        self.assertEqual(file_risk("Edit", "D:\\Coding\\x.py", WS, ["D:\\Coding"])[0], "ok")
        self.assertEqual(file_risk("Edit", "C:\\Windows\\x.ini", WS, ["D:\\Coding"])[0], "ask")
        self.assertEqual(file_risk("Read", "C:\\Windows\\x.ini", WS, [])[0], "ok")


if __name__ == "__main__":
    unittest.main()
