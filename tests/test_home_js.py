import json
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which('node'), 'Node.js não instalado')
class HomeJavaScriptTest(unittest.TestCase):
    def test_install_links_for_https_and_http(self):
        script = Path(__file__).resolve().parents[1] / 'app/static/js/home.js'
        harness = r'''
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
function render(protocol, host) {
  const elements = {
    'manifest-url': {value: ''},
    'copy-button': {addEventListener() {}},
    'copy-message': {},
    'install-link': {href: '/manifest.json'},
    'nuvio-install-link': {href: '#instalar'}
  };
  vm.runInNewContext(code, {
    URL, window: {location: {protocol, host, origin: `${protocol}//${host}`}},
    document: {getElementById: id => elements[id]}
  });
  return [elements['manifest-url'].value, elements['install-link'].href,
          elements['nuvio-install-link'].href];
}
console.log(JSON.stringify([render('https:', 'addon.example:8443'),
                            render('http:', 'localhost:5000')]));
'''
        result = subprocess.run(['node', '-e', harness, str(script)], check=True,
                                capture_output=True, text=True)
        self.assertEqual(json.loads(result.stdout), [
            ['https://addon.example:8443/manifest.json',
             'stremio://addon.example:8443/manifest.json',
             'nuvio://addon.example:8443/manifest.json'],
            ['http://localhost:5000/manifest.json',
             'stremio://localhost:5000/manifest.json', '#instalar'],
        ])
