"""Execute only CLI help/plans under the same fail-closed offline test guard."""
from pathlib import Path
import runpy
import sys

from offline_guard import install

install()
target = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(target.parent))
sys.argv = [str(target), *sys.argv[2:]]
runpy.run_path(str(target), run_name='__main__')
