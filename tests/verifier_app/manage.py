#!/usr/bin/env python3
"""Django management script."""
import os
import sys

def main():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "schedule_service.settings")
    from django.core.management import execute_from_command_line
    execute_from_command_line(sys.argv)

if __name__ == "__main__":
    main()
