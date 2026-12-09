#!/bin/bash
set -e

python bin/manage.py migrate --no-input
python bin/manage.py createcachetable
python bin/manage.py sync_apigateway_if_changed
