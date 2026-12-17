"""Launcher for the local batch workbench (GUI browsers on macOS)."""
import subprocess
import sys
import webbrowser

FOCUS_SCRIPT = """
function run(argv) {
    const base = argv[0], marker = "?batch=" + argv[1];
    const roots = [base, base.replace("127.0.0.1", "localhost")];
    let previous = null, uncertain = false;

    function select(match, refresh) {
        const {browser, win, index, safari} = match;
        const tab = win.tabs[index];
        if (tab.url() !== match.url) return "changed";
        if (safari) win.currentTab = tab;
        else win.activeTabIndex = index + 1;
        if (!safari && win.minimized()) win.minimized = false;
        win.index = 1;
        browser.activate();
        if (refresh) {
            tab.url = match.url.split(/[?#]/)[0] + marker;
        }
        return "focused";
    }

    // A headless Chrome process can report running but never answer Apple
    // events. Address the actual GUI process, not an arbitrary bundle instance.
    ObjC.import("AppKit");
    const workspace = $.NSWorkspace.sharedWorkspace;
    const preferred = workspace.URLForApplicationToOpenURL($.NSURL.URLWithString(base));
    const supported = ["com.microsoft.edgemac", "com.google.Chrome", "com.apple.Safari"];
    const browsers = workspace.runningApplications.js.filter(app =>
        Number(app.activationPolicy) === 0 && supported.includes(ObjC.unwrap(app.bundleIdentifier)));
    const isDefault = app => Number(app.bundleURL.isEqual(preferred));
    browsers.sort((a, b) => isDefault(b) - isDefault(a));
    for (const app of browsers) {
        try {
            const browser = Application(Number(app.processIdentifier));
            const safari = ObjC.unwrap(app.bundleIdentifier) === "com.apple.Safari";
            for (const win of browser.windows()) {
                const urls = win.tabs.url();
                for (let index = 0; index < urls.length; index++) {
                    const url = urls[index];
                    if (!url || !roots.includes(url.split(/[?#]/)[0].replace(/index[.]html$/, ""))) continue;
                    const match = {browser, win, index, url, safari};
                    if (url.split("#")[0].endsWith(marker)) return select(match, false);

                    if (!previous) previous = match;
                }
            }
        } catch (error) {
            uncertain = true;
        }
    }
    if (previous) return select(previous, argv[2] !== "live");
    return uncertain ? "unknown" : "absent";
}
"""


def open_tool_page(address, session_id, pages):
    if sys.platform == "darwin":
        try:
            result = subprocess.run(
                ["osascript", "-l", "JavaScript", "-e", FOCUS_SCRIPT,
                 address, session_id, "live" if pages else "detached"],
                capture_output=True, text=True, timeout=6)
            outcome = result.stdout.strip() if result.returncode == 0 else "unknown"
        except (OSError, subprocess.TimeoutExpired):
            outcome = "unknown"
        if outcome == "focused":
            print("已唤起现有工具页。", flush=True)
            return
        if outcome != "absent":
            print("无法确认工具页状态，未重复打开。请检查系统设置中的自动化权限，或手动切换至工具页。", flush=True)
            return
    if pages:
        print("已有工具页连接，请切换至该页面。", flush=True)
        return
    if not webbrowser.open(address):
        print("请复制上方地址访问工作台。", flush=True)
