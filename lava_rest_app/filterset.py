# Copyright (C) 2013-2015 Philip Neustrom <philipn@gmail.com>
# Copyright (C) 2016-2020 Ryan P Kilby <kilbyr@gmail.com>
# Copyright (C) 2026 Linaro Limited
# SPDX-License-Identifier: MIT

import copy
from collections import OrderedDict

from django.db.models.constants import LOOKUP_SEP
from django.utils.module_loading import import_string
from django_filters import rest_framework as drf_filters
from django_filters.filterset import FilterSetMetaclass as BaseFilterSetMetaclass


def related(filterset, filter_name):
    if not filterset.relationship:
        return filter_name
    return LOOKUP_SEP.join([filterset.relationship, filter_name])


class RelatedFilter(drf_filters.ModelChoiceFilter):
    """
    Filter on a relation, and across it with the filters of another FilterSet.

    "<name>=<pk>" filters on the related object, and "<name>__<param>"
    applies "<param>" of the related FilterSet. The related FilterSet can be
    given as a class or as the name of a class in the same module.
    """

    def __init__(self, filterset, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.filterset = filterset

    def bind_filterset(self, filterset):
        if not hasattr(self, "bound_filterset"):
            self.bound_filterset = filterset

    @property
    def filterset(self):
        if isinstance(self._filterset, str):
            try:
                self._filterset = import_string(self._filterset)
            except ImportError:
                path = ".".join([self.bound_filterset.__module__, self._filterset])
                self._filterset = import_string(path)
        return self._filterset

    @filterset.setter
    def filterset(self, value):
        self._filterset = value


class FilterSetMetaclass(BaseFilterSetMetaclass):
    def __new__(mcs, name, bases, attrs):
        new_class = super().__new__(mcs, name, bases, attrs)

        new_class.related_filters = OrderedDict(
            (name, f)
            for name, f in new_class.declared_filters.items()
            if isinstance(f, RelatedFilter)
        )
        for f in new_class.related_filters.values():
            f.bind_filterset(new_class)

        return new_class


class FilterSet(drf_filters.FilterSet, metaclass=FilterSetMetaclass):
    """
    A django-filter FilterSet that also accepts "<param>!=<value>" to negate
    any filter, and filters across RelatedFilter relations.
    """

    def __init__(self, data=None, queryset=None, *, relationship=None, **kwargs):
        self.base_filters = self.get_filter_subset(data or {}, relationship)

        super().__init__(data, queryset, **kwargs)

        self.relationship = relationship
        self.related_filtersets = self.get_related_filtersets()
        self.filters = self.get_request_filters()

    @classmethod
    def get_filter_subset(cls, params, rel=None):
        filter_names = {cls.get_param_filter_name(param, rel) for param in params}
        filter_names = {f for f in filter_names if f is not None}
        return OrderedDict(
            (k, v) for k, v in cls.base_filters.items() if k in filter_names
        )

    @classmethod
    def get_param_filter_name(cls, param, rel=None):
        if not param:
            return param

        if param == rel:
            return None

        prefix = "{}{}".format(rel or "", LOOKUP_SEP)
        if rel and param.startswith(prefix):
            param = param[len(prefix) :]

        if param in cls.base_filters:
            return param

        if param[-1] == "!" and param[:-1] in cls.base_filters:
            return param[:-1]

        for name in sorted(cls.related_filters, reverse=True):
            if param.startswith(f"{name}{LOOKUP_SEP}"):
                return name

        return None

    def get_request_filters(self):
        requested_filters = OrderedDict()
        for filter_name, f in self.filters.items():
            requested_filters[filter_name] = f

            exclude_name = "%s!" % filter_name
            if related(self, exclude_name) in self.data:
                f_copy = copy.deepcopy(self.base_filters[filter_name])
                f_copy.parent = f.parent
                f_copy.model = f.model
                f_copy.exclude = not f.exclude

                requested_filters[exclude_name] = f_copy

        return requested_filters

    def get_related_filtersets(self):
        related_filtersets = OrderedDict()

        for related_name in self.related_filters:
            if related_name not in self.filters:
                continue

            f = self.filters[related_name]
            related_filtersets[related_name] = f.filterset(
                data=self.data,
                queryset=f.get_queryset(self.request),
                relationship=related(self, related_name),
                request=self.request,
                prefix=self.form_prefix,
            )

        return related_filtersets

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        return self.filter_related_filtersets(queryset)

    def filter_related_filtersets(self, queryset):
        for related_name, related_filterset in self.related_filtersets.items():
            prefix = f"{related(self, related_name)}{LOOKUP_SEP}"
            if not any(value.startswith(prefix) for value in self.data):
                continue

            field = self.filters[related_name].field
            to_field_name = getattr(field, "to_field_name", "pk") or "pk"

            field_name = self.filters[related_name].field_name
            lookup_expr = LOOKUP_SEP.join([field_name, "in"])

            subquery = related_filterset.qs.values(to_field_name)
            queryset = queryset.filter(**{lookup_expr: subquery})

            if self.related_filters[related_name].distinct:
                queryset = queryset.distinct()

        return queryset

    def get_form_class(self):
        filterset = self

        class Form(super().get_form_class()):
            def add_prefix(self, field_name):
                return super().add_prefix(related(filterset, field_name))

            def clean(self):
                cleaned_data = super().clean()

                for related_filterset in filterset.related_filtersets.values():
                    for key, error in related_filterset.form.errors.items():
                        filterset.form.errors[related(related_filterset, key)] = error

                return cleaned_data

        return Form
