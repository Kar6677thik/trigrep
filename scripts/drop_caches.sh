#!/bin/sh
# The only privileged step of a cold block (SPEC 6.4): flush dirty pages, then
# drop the page cache, dentries and inodes. Run as: sudo -n sh scripts/drop_caches.sh
set -eu
sync
echo 3 > /proc/sys/vm/drop_caches
