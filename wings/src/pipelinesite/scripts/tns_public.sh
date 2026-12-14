#!/bin/bash
# Refresh the TNS public-object catalog used by the WINGS mosaic viewer.
# TNS publishes tns_public_objects.csv.zip shortly after 00:00 UTC.

source="tns_public"
source /home/ckilpatrick/.bashrc
source $CRON_SRC/cron.sh
cron_start $source $$

export PIPELINESITE_DEMO=1
cd /data/ckilpatrick/WINGS/wings/src/pipelinesite
.venv/bin/python manage.py update_tns_cache >>$outlog 2>>$outerr
