import sys

from job_automation.entrypoints.app import main
from job_automation.entrypoints.config import load_env_files

load_env_files()  # ./.env then the project's .env: works from any folder; shell exports win
raise SystemExit(main(sys.argv[1:]))
