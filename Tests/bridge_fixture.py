"""只用测试配对参数加载 Bridge，不读取本机用户的凭据。"""

import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Bridge'))
with patch.dict(os.environ, GRAIN_DEVICE='test', GRAIN_PIN='000000', GRAIN_TOKEN='test'):
    import playback
    import server

__all__ = ['playback', 'server']
