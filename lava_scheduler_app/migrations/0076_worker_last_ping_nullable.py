# Copyright (C) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
#
# Author: Christopher Obbard <chris.obbard@oss.qualcomm.com>
#
# SPDX-License-Identifier: GPL-2.0-or-later

# A worker that has never pinged the server has no last ping: stop
# defaulting to the creation time.

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("lava_scheduler_app", "0075_remove_irc_notifications")]

    operations = [
        migrations.AlterField(
            model_name="worker",
            name="last_ping",
            field=models.DateTimeField(
                blank=True, default=None, null=True, verbose_name="Last ping"
            ),
        ),
    ]
