import sys

from job_automation.app import dispatch_cli
from job_automation.config import load_env_files

load_env_files()  # ./.env then the project's .env: works from any folder; shell exports win
raise SystemExit(dispatch_cli(sys.argv[1:]))
