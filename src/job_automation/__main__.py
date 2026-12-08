import sys

from dotenv import load_dotenv

from job_automation import job_search_cli

load_dotenv(".env")  # `python -m job_automation <action>`: ./.env fills unset settings; shell exports win
raise SystemExit(job_search_cli.main(sys.argv[1:]))
