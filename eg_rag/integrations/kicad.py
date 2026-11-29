"""Versioned local KiCad CLI adapter; no model-generated shell commands."""
import hashlib
import importlib.metadata
import json
import os
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path


def digest(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source,'sha256').hexdigest()


class KiCad:
    def __init__(self, root, home=None):
        self.root=Path(root).resolve()
        self.home=Path(home or self.root/'tools/kicad/10.0').resolve()
        self.cli=self.home/'bin/kicad-cli.exe'
        self.symbols=self.home/'share/kicad/symbols'
        self.footprints=self.home/'share/kicad/footprints'
        config_dir=self.root/'runtime/eda-config'
        config_dir.mkdir(parents=True,exist_ok=True)
        font_config=config_dir/'fonts.conf'
        fonts=ET.Element('fontconfig')
        ET.SubElement(fonts,'dir').text=str(Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts')
        ET.SubElement(fonts,'cachedir').text=str(config_dir/'font-cache')
        ET.ElementTree(fonts).write(font_config,encoding='utf-8',xml_declaration=True)
        self.env=dict(os.environ,KICAD_CONFIG_HOME=str(self.root/'runtime/eda-config'),
                      KICAD_DOCUMENTS_HOME=str(self.root/'runtime/eda-documents'),
                      KICAD_SYMBOL_DIR=str(self.symbols),KICAD10_SYMBOL_DIR=str(self.symbols),
                      KICAD10_FOOTPRINT_DIR=str(self.footprints),FONTCONFIG_FILE=str(font_config))
        if not self.cli.is_file() or not self.symbols.is_dir():
            raise ValueError('KiCad CLI/symbol library not found; prepare the local EDA toolchain first.')

    def run(self, args, directory, name, timeout=120):
        directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
        command=[str(self.cli),*map(str,args)]
        result=subprocess.run(command,capture_output=True,env=self.env,timeout=timeout)
        record={'command':command,'exit_code':result.returncode,
                'stdout':result.stdout.decode('utf-8',errors='replace'),
                'stderr':result.stderr.decode('utf-8',errors='replace')}
        (directory/(name+'.json')).write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
        return record

    def inspect(self, directory):
        result=self.run(['version'],directory,'kicad-version')
        if result['exit_code'] or not result['stdout'].strip(): raise RuntimeError('KiCad version probe failed')
        return {'version':result['stdout'].strip(),'cli':str(self.cli),'cli_sha256':digest(self.cli),
                'symbols':str(self.symbols),'footprints':str(self.footprints),
                'python_packages':{name:importlib.metadata.version(name) for name in ('kicad-sch-api','sexpdata')}}
