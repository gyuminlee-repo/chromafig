import atexit
import os
import shutil
import tempfile

# The web app remembers output folders in a per-user config folder. Point it at a
# scratch folder so test runs never read or write the real one.
_CONFIG_DIR = tempfile.mkdtemp(prefix="chromafig_config_")
os.environ["CHROMAFIG_CONFIG_DIR"] = _CONFIG_DIR
atexit.register(shutil.rmtree, _CONFIG_DIR, True)
