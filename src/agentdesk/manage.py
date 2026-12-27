import os
import sys

def main():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "agentdesk.settings")
    try:
        from django.core.management import execute_from_command_line
    except ImportError:
        raise SystemExit("Install server dependencies: pip install 'agentdesk-hub[server]'")
    execute_from_command_line(sys.argv)

if __name__ == "__main__":
    main()
