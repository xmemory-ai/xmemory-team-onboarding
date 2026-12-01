"""Which origin step 2 suggests: an exported one, where xmemcli signed in, the deployment file, the default."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))


class OriginTest(unittest.TestCase):
    """Which origin the page suggests: an exported one, where xmemcli signed in, the deployment file, the default."""

    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in ('XMEM_API_URL', 'XMEM_RC_DIR')}
        os.environ.pop('XMEM_API_URL', None)
        self.directory = tempfile.TemporaryDirectory()
        self.workspace = Path(self.directory.name) / 'workspace'
        (self.workspace / '.git').mkdir(parents=True)
        os.environ['XMEM_RC_DIR'] = str(self.workspace)

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.directory.cleanup()

    def test_signed_in_origin_comes_before_the_deployment_file(self):
        import xmemory_origin as origin
        found = origin.suggest(self.workspace)
        if not (Path.home() / '.xmemrc.json').exists():
            self.assertEqual(found, {'api_url': 'https://api.xmemory.ai', 'source': 'xmemcli default'})
        (self.workspace / 'xmemory-deployment.json').write_text(json.dumps(
            {'name': 'Example', 'api_url': 'https://memory.example.test/xmem/', 'console_url': 'https://memory.example.test/console'}))
        (self.workspace / '.xmemrc.json').write_text(json.dumps({'email': '', 'api_url': '', 'api_key': ''}))
        self.assertEqual(origin.suggest(self.workspace), {'api_url': 'https://memory.example.test/xmem', 'source': 'xmemory-deployment.json',
                                                          'name': 'Example', 'console_url': 'https://memory.example.test/console'})
        self.assertEqual(origin.console_for(self.workspace, 'https://memory.example.test/xmem'), 'https://memory.example.test/console')
        (self.workspace / '.xmemrc.json').write_text(json.dumps({'email': 'x', 'api_url': 'http://localhost:8000', 'api_key': 'secret'}))
        self.assertEqual(origin.suggest(self.workspace / 'output'), {'api_url': 'http://localhost:8000', 'source': '.xmemrc.json'})
        self.assertIsNone(origin.console_for(self.workspace, 'http://localhost:8000'))
        os.environ['XMEM_API_URL'] = 'https://exported.example.test'
        self.assertEqual(origin.suggest(self.workspace)['source'], 'XMEM_API_URL')

    def test_only_http_origins_are_accepted(self):
        import xmemory_origin as origin
        self.assertEqual(origin.normalize(' https://memory.example.test/xmem/ '), 'https://memory.example.test/xmem')
        for bad in ('', 'memory.example.test', 'ftp://x', 'https://x y', 'https://x/?a=1', None):
            self.assertIsNone(origin.normalize(bad), bad)


if __name__ == '__main__':
    unittest.main()
