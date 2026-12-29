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
    parser.add_argument("command", choices=["ui", "discover", "enrich"],
                        help="ui = open the web app (recommended); discover/enrich = command-line mode")
    args = parser.parse_args()
    if args.command == "ui":
        subprocess.run([sys.executable, "-m", "streamlit", "run", "app.py"])
    elif args.command == "discover":
        from discovery.run_discovery import main as discover
        discover()
    else:
        from enrichment.enrich_selected import main as enrich
        enrich()


if __name__ == "__main__":
    main()
