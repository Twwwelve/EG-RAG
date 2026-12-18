"""Keep new validation runs out of persistent workspaces unless explicitly retained."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


def validation_dir(root, suite, cleanup):
    if suite not in {'m0-negative-checks','pcb-validation','tmp117-validation'}:
        raise ValueError('Unknown EDA suite')
    if os.getenv('EG_KEEP_EDA_CHECKS') == '1':
        folder = root/'runtime'/suite/uuid4().hex
        folder.mkdir(parents=True)
        return folder
    run = TemporaryDirectory(prefix='eg-check-')
    cleanup(run.cleanup)
    return Path(run.name)
