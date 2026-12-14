import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'scripts'))
import server


class WorkbenchTests(unittest.TestCase):
    def test_open_reuses_only_verified_workbench(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            command = [sys.executable,'-E','-S','-Bu',server.__file__,'--data',tmp]
            with subprocess.Popen(command,stdout=subprocess.PIPE,text=True) as process:
                try:
                    url = process.stdout.readline().strip()
                    self.assertTrue(url.startswith('http://127.0.0.1:'))
                    with patch.object(sys,'argv',[*command[4:],'--open']), patch.object(server.webbrowser,'open') as launch:
                        server.main()
                        launch.assert_called_once_with(url)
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
