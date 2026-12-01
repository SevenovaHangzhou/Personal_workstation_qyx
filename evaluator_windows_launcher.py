"""Administrator launcher with an independent Windows OTA data directory."""
import os
os.environ['ORBIT_APP_PROFILE'] = 'work'
os.environ['ORBIT_EVALUATOR_BUILD'] = '1'
from windows_launcher import main
if __name__ == '__main__':
    raise SystemExit(main())
