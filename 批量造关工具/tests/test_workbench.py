from contextlib import ExitStack
import json
import socket
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'scripts'))
import server
import launcher


class WorkbenchTests(unittest.TestCase):
    def test_reload_can_queue_parallel_asset_connections(self):
        # Hold the accept loop while two pages open their scripts and styles.
        with server.LocalServer(('127.0.0.1', 0), server.Handler) as httpd, ExitStack() as stack:
            for _ in range(12):
                stack.enter_context(socket.create_connection(httpd.server_address, timeout=1))
            httpd.socket.settimeout(1)
            for _ in range(12):
                connection, _ = httpd.get_request()
                connection.close()

    def test_mac_launch_requires_confirmed_absence(self):
        url = 'http://127.0.0.1:56689/'
        with patch.object(sys, 'platform', 'darwin'), patch.object(launcher.subprocess, 'run') as invoke, \
                patch.object(launcher.webbrowser, 'open') as browser:
            invoke.return_value.returncode = 0
            for outcome, pages in [('focused', 0), ('unknown', 0), ('changed', 0), ('absent', 1)]:
                invoke.return_value.stdout = outcome
                launcher.open_tool_page(url, 'session', pages)
                browser.assert_not_called()
            launcher.open_tool_page(url, 'session', 0)
            browser.assert_called_once_with(url)
            invoke.side_effect = subprocess.TimeoutExpired('osascript', 6)
            launcher.open_tool_page(url, 'session', 0)
            browser.assert_called_once_with(url)

    def test_launch_rejects_previous_service_before_accessing_page_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = Path(tmp) / '.workbench.json'
            record = {'port': 56689, 'instance': 'old'}
            info.write_text(json.dumps(record))
            with patch.object(server, 'HTTPConnection') as connect, patch.object(
                    server.time, 'monotonic', side_effect=[0, 4]):
                reply = connect.return_value.getresponse.return_value
                reply.status = 200
                reply.read.return_value = b'{"instance":"old"}'
                with self.assertRaisesRegex(ValueError, '旧版工作台'):
                    server.existing_port(info)

    def test_open_reuses_only_verified_workbench(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            command = [sys.executable,'-E','-S','-Bu',server.__file__,'--data',tmp]
            with subprocess.Popen(command,stdout=subprocess.PIPE,text=True) as process:
                try:
                    url = process.stdout.readline().strip()
                    self.assertTrue(url.startswith('http://127.0.0.1:'))
                    with patch.object(sys,'argv',[*command[4:],'--open']), patch.object(server,'open_tool_page') as launch:
                        server.main()
                        launch.assert_called_once_with(url,json.loads((data/'.workbench.json').read_text())['instance'],0)
                        launch.reset_mock()
                        info = data / '.workbench.json'
                        values = json.loads(info.read_text())
                        info.write_text(json.dumps({**values,'instance':'wrong'}))
                        with self.assertRaisesRegex(ValueError,'重新启动'):
                            server.main()
                        launch.assert_not_called()
                    with self.assertRaisesRegex(ValueError,'已有'):
                        server.acquire_profile(data)
                finally:
                    process.terminate()
                    process.wait(timeout=10)
            self.assertFalse((data / '.workbench.json').exists())
            with server.acquire_profile(data):
                pass
