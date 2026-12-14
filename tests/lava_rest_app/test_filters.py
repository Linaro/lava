# Copyright (C) 2026 Linaro Limited
# SPDX-License-Identifier: GPL-2.0-or-later

import pytest
from django.contrib.auth.models import Group, User
from django.test import RequestFactory
from rest_framework.test import APIClient

from lava_rest_app.v02.views import TestJobViewSet
from lava_results_app.models import TestCase, TestSet, TestSuite
from lava_scheduler_app.models import (
    Alias,
    Architecture,
    Core,
    Device,
    DeviceType,
    Tag,
    TestJob,
    Worker,
)
from lava_server.compat import NoMarkupFilterBackend


@pytest.fixture
def data(db):
    admin = User.objects.create(username="admin", is_superuser=True)
    alice = User.objects.create(username="alice")
    bob = User.objects.create(username="bob")
    g1 = Group.objects.create(name="g1")
    g2 = Group.objects.create(name="g2")
    alice.groups.add(g1, g2)
    bob.groups.add(g2)

    arm64 = Architecture.objects.create(name="arm64")
    x86 = Architecture.objects.create(name="x86_64")
    a53 = Core.objects.create(name="cortex-a53")
    a72 = Core.objects.create(name="cortex-a72")
    qemu = DeviceType.objects.create(name="qemu", architecture=x86)
    rpi4 = DeviceType.objects.create(name="rpi4", architecture=arm64)
    rpi4.cores.add(a72)
    juno = DeviceType.objects.create(name="juno", architecture=arm64)
    juno.cores.add(a53, a72)
    Alias.objects.create(name="pi4", device_type=rpi4)

    t1 = Tag.objects.create(name="t1")
    t2 = Tag.objects.create(name="t2")
    w1 = Worker.objects.create(hostname="w1", health=Worker.HEALTH_ACTIVE)
    w2 = Worker.objects.create(hostname="w2", health=Worker.HEALTH_MAINTENANCE)

    d_qemu = Device.objects.create(
        hostname="qemu-01", device_type=qemu, worker_host=w1, physical_owner=alice
    )
    d_qemu.tags.add(t1, t2)
    d_rpi = Device.objects.create(
        hostname="rpi4-01", device_type=rpi4, worker_host=w2, physical_group=g1
    )
    d_rpi.tags.add(t1)

    j1 = TestJob.objects.create(
        submitter=admin,
        requested_device_type=qemu,
        actual_device=d_qemu,
        health_check=True,
        health=TestJob.HEALTH_COMPLETE,
    )
    d_qemu.last_health_report_job = j1
    d_qemu.save()
    j2 = TestJob.objects.create(
        submitter=alice, requested_device_type=rpi4, actual_device=d_rpi
    )
    j2.tags.add(t1, t2)
    j3 = TestJob.objects.create(submitter=bob)
    j4 = TestJob.objects.create(submitter=alice, requested_device_type=juno)
    j4.tags.add(t2)

    lava = TestSuite.objects.create(name="lava", job=j2)
    smoke = TestSuite.objects.create(name="smoke", job=j2)
    set1 = TestSet.objects.create(name="set1", suite=smoke)
    TestCase.objects.create(name="boot", suite=lava, result=TestCase.RESULT_PASS)
    TestCase.objects.create(
        name="ls", suite=smoke, test_set=set1, result=TestCase.RESULT_FAIL
    )

    client = APIClient()
    client.force_authenticate(user=admin)
    return {
        "client": client,
        "jobs": {"j1": j1.id, "j2": j2.id, "j3": j3.id, "j4": j4.id},
        "t1": t1.id,
    }


def names(data, response):
    ids = {v: k for k, v in data["jobs"].items()}
    found = []
    for item in response.json()["results"]:
        if "hostname" in item:
            found.append(item["hostname"])
        elif "username" in item:
            found.append(item["username"])
        elif "submit_time" in item:
            found.append(ids[item["id"]])
        else:
            found.append(item["name"])
    return sorted(found)


def get(data, query):
    if query.startswith("tests/"):
        query = "jobs/%d/%s" % (data["jobs"]["j2"], query)
    return data["client"].get("/api/v0.2/" + query)


@pytest.mark.parametrize(
    "query,expected",
    [
        ("jobs/?requested_device_type__name=rpi4", ["j2"]),
        ("jobs/?requested_device_type__architecture__name=arm64", ["j2", "j4"]),
        (
            "jobs/?requested_device_type__architecture__name__in=arm64,x86_64",
            ["j1", "j2", "j4"],
        ),
        ("jobs/?requested_device_type__cores__name=cortex-a53", ["j4"]),
        ("jobs/?requested_device_type__alias__name=pi4", ["j2"]),
        ("jobs/?actual_device__device_type__architecture__name=arm64", ["j2"]),
        ("jobs/?actual_device__worker_host__hostname=w1", ["j1"]),
        ("jobs/?actual_device__worker_host__health=Maintenance", ["j2"]),
        ("jobs/?actual_device__last_health_report_job__health=Complete", ["j1"]),
        ("jobs/?tags__name=t1", ["j2"]),
        ("jobs/?submitter__username=alice", ["j2", "j4"]),
        ("jobs/?submitter__group__name=g2", ["j2", "j3", "j4"]),
        ("devices/?device_type__architecture__name=arm64", ["rpi4-01"]),
        ("devices/?physical_owner__group__name=g1", ["qemu-01"]),
        ("devices/?physical_group__name=g1", ["rpi4-01"]),
        ("devices/?tags__name=t2", ["qemu-01"]),
        ("devices/?worker_host__hostname=w2", ["rpi4-01"]),
        (
            "devices/?last_health_report_job__actual_device__hostname=qemu-01",
            ["qemu-01"],
        ),
        ("devicetypes/?alias__name=pi4", ["rpi4"]),
        ("devicetypes/?cores__name=cortex-a53", ["juno"]),
        ("devicetypes/?architecture__name__startswith=x86", ["qemu"]),
        ("permissions/devicetypes/?device_type__name=qemu", []),
        ("tests/?suite__name=smoke", ["ls"]),
        ("tests/?test_set__suite__name=smoke", ["ls"]),
    ],
)
def test_filter_across_relations(data, query, expected):
    response = get(data, query)
    assert response.status_code == 200, response.content
    assert names(data, response) == expected


@pytest.mark.parametrize(
    "query,expected",
    [
        ("jobs/?requested_device_type=rpi4", ["j2"]),
        ("jobs/?actual_device=qemu-01", ["j1"]),
        ("devices/?worker_host=w1", ["qemu-01"]),
        ("devicetypes/?architecture=arm64", ["juno", "rpi4"]),
        ("devicetypes/?cores=cortex-a72", ["juno", "rpi4"]),
    ],
)
def test_filter_on_related_primary_key(data, query, expected):
    response = get(data, query)
    assert response.status_code == 200, response.content
    assert names(data, response) == expected


def test_filter_on_related_primary_key_m2m(data):
    response = get(data, "jobs/?tags=%d" % data["t1"])
    assert response.status_code == 200
    assert names(data, response) == ["j2"]


@pytest.mark.parametrize(
    "query,key",
    [
        ("jobs/?requested_device_type=nonexistent", "requested_device_type"),
        ("jobs/?tags=999999", "tags"),
        ("devices/?worker_host=w3", "worker_host"),
    ],
)
def test_filter_on_unknown_related_primary_key(data, query, key):
    response = get(data, query)
    assert response.status_code == 400
    assert list(response.json()) == [key]


@pytest.mark.parametrize(
    "query,expected",
    [
        ("devices/?hostname!=qemu-01", ["rpi4-01"]),
        ("devicetypes/?name!=qemu", ["juno", "rpi4"]),
        ("jobs/?id!=%(j1)d", ["j2", "j3", "j4"]),
        ("jobs/?id__lt=%(j4)d&id!=%(j1)d", ["j2", "j3"]),
        ("jobs/?requested_device_type!=rpi4", ["j1", "j3", "j4"]),
        ("jobs/?requested_device_type__name!=rpi4", ["j1", "j4"]),
        (
            "jobs/?requested_device_type__name!=rpi4"
            "&requested_device_type__architecture__name=arm64",
            ["j4"],
        ),
        ("jobs/?actual_device__worker_host__hostname!=w1", ["j2"]),
        ("jobs/?tags__name!=t1", ["j2", "j4"]),
        ("tests/?name!=boot", ["ls"]),
        ("tests/?suite__name!=lava", ["ls"]),
    ],
)
def test_negation(data, query, expected):
    response = get(data, query % data["jobs"])
    assert response.status_code == 200, response.content
    assert names(data, response) == expected


@pytest.mark.parametrize(
    "query,excluded,included",
    [
        ("users/?username!=alice", "alice", {"admin", "bob"}),
        ("groups/?name!=g1", "g1", {"g2"}),
    ],
)
def test_negation_without_filterset_class(data, query, excluded, included):
    response = get(data, query)
    assert response.status_code == 200, response.content
    found = set(names(data, response))
    assert excluded not in found
    assert included <= found


@pytest.mark.parametrize(
    "query",
    [
        "jobs/?id=abc",
        "jobs/?id!=abc",
        "jobs/?requested_device_type__core_count=abc",
        "jobs/?actual_device__worker_host__health=bogus",
        "devices/?device_type__core_count=abc",
        "devices/?last_health_report_job__health=bogus",
    ],
)
def test_invalid_value(data, query):
    response = get(data, query)
    assert response.status_code == 400


@pytest.mark.parametrize(
    "query,expected",
    [
        ("jobs/?unknown=1", ["j1", "j2", "j3", "j4"]),
        ("jobs/?unknown!=1", ["j1", "j2", "j3", "j4"]),
        ("devices/?device_type__name__nope=x", ["qemu-01", "rpi4-01"]),
    ],
)
def test_unknown_parameter_is_ignored(data, query, expected):
    response = get(data, query)
    assert response.status_code == 200
    assert names(data, response) == expected


@pytest.mark.django_db
def test_browsable_api_skips_filter_form():
    request = RequestFactory().get("/api/v0.2/jobs/")
    view = TestJobViewSet()
    assert NoMarkupFilterBackend().to_html(request, TestJob.objects.all(), view) == ""
