"""No private paths, file contents or destructive actions in the inventory."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from checks.eda_output import validation_dir

from scripts.storage_report import inventory


class StorageReport(unittest.TestCase):
    def test_new_checks_are_ephemeral_unless_requested(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            cleanup = []
            with patch.dict(os.environ,EG_KEEP_EDA_CHECKS='0'):
                temp = validation_dir(root,'pcb-validation',cleanup.append)
                self.assertTrue(temp.is_dir())
                self.assertFalse((root/'runtime').exists())
                cleanup.pop()()
                self.assertFalse(temp.exists())
            with patch.dict(os.environ,EG_KEEP_EDA_CHECKS='1'):
                saved = validation_dir(root,'pcb-validation',cleanup.append)
                self.assertEqual(saved.parent,root/'runtime/pcb-validation')
                self.assertNotEqual(saved,validation_dir(root,'pcb-validation',cleanup.append))
                self.assertTrue(saved.is_dir())
                self.assertFalse(cleanup)

    def test_read_only_categories_and_age(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            paths = ['runtime/pcb-validation/a.log','runtime/models/__pycache__/model.pyc',
                     'eg_rag/__pycache__/app.pyc','workspaces/secret-project/file.pyc',
                     'runtime/downloads/a.exe','runtime/eg-rag-designs/main.zip']
            for path in paths:
                item = root/path
                item.parent.mkdir(exist_ok=True,parents=True)
                item.write_bytes(b'1234')
                os.utime(item,(100000,100000))
            data = inventory(root)
            self.assertEqual(data['bytes'],24)
            self.assertEqual(data['groups']['工程验证']['older_bytes'],4)
            self.assertEqual(data['groups']['源码与检查器缓存']['bytes'],4)
            self.assertEqual(data['groups']['工程产物']['policy'],'保留')
            self.assertEqual(data['groups']['检索模型']['policy'],'保留')
            self.assertNotIn('secret-project',json.dumps(data))
            self.assertTrue(all((root/p).is_file() for p in paths))
