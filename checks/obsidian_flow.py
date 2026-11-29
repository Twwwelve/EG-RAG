"""Resolve the exact registered vault instead of an ambiguous folder name."""
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs,urlsplit
from eg_rag.integrations.obsidian import vault_uri


class ObsidianFlow(unittest.TestCase):
    def test_exact_vault_registration_and_missing_vault(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);vault=root/'folder with 空格';vault.mkdir()
            registry=root/'obsidian.json'
            registry.write_text(json.dumps({'vaults':{'first':{'path':str(root/'other')},'second':{'path':str(vault)}}}),encoding='utf-8')
            uri=vault_uri(vault,registry)
            self.assertEqual(urlsplit(uri).scheme,'obsidian')
            self.assertEqual(parse_qs(urlsplit(uri).query),{'vault':['second']})
            with self.assertRaises(ValueError):vault_uri(root/'missing',registry)
            with self.assertRaises(ValueError):vault_uri(vault,root/'not-installed.json')
