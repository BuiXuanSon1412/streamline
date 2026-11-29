#!/usr/bin/env python
import os
import sys

if __name__ == "__main__":
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "streamline.config.settings.dev")
    # A one-off command needs no connection pool, and Python complains at exit about
    # the pool's threads if it opens one.
    os.environ["DB_POOL_SIZE"] = "0"
    from django.core.management import execute_from_command_line

    execute_from_command_line(sys.argv)
