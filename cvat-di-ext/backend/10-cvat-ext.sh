#!/usr/bin/env bash
export CVAT_BASE_SETTINGS_MODULE="${CVAT_BASE_SETTINGS_MODULE:-cvat.settings.production}"
export DJANGO_SETTINGS_MODULE="cvat_ext.settings"

