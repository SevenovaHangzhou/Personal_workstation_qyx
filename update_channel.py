"""Application identity shared by the updater and the Windows bootstrap."""
import os
import sys
from app_profile import PROFILE

EVALUATOR = os.environ.get('ORBIT_EVALUATOR_BUILD') == '1'
SLUG = 'orbit-evaluator' if EVALUATOR else PROFILE.slug
APP_ID = 'com.sevenova.OrbitEvaluator' if EVALUATOR else PROFILE.app_id
DATA_NAME = 'OrbitEvaluator' if EVALUATOR else PROFILE.data_name


def ota_supported():
    return not EVALUATOR or sys.platform == 'win32'
