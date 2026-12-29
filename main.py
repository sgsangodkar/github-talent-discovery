import argparse
import subprocess
import sys

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def main():
    parser = argparse.ArgumentParser(description="GitHub talent discovery")
    parser.add_argument("command", choices=["ui", "slack", "discover", "enrich"],
                        help="ui = web app with GitHub and Slack pages (recommended); slack = Slack page only; "
                             "discover/enrich = GitHub command-line mode")
    args = parser.parse_args()
    if args.command == "slack":
        subprocess.run([sys.executable, "-m", "streamlit", "run", "slack_talent_search/app.py"])
    elif args.command == "ui":
        # home.py is a switcher between the GitHub page (app.py) and the Slack page
        subprocess.run([sys.executable, "-m", "streamlit", "run", "home.py"])
    elif args.command == "discover":
        from discovery.run_discovery import main as discover
        discover()
    else:
        from enrichment.enrich_selected import main as enrich
        enrich()


if __name__ == "__main__":
    main()
