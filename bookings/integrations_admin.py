"""
Admin, Integrations: one page to paste keys for outside services, see which are connected,
copy the webhook addresses those services need, and check the keys work.

Only superusers see it. Saved secrets are never shown again, only their last four
characters; a blank box keeps what's saved.
"""

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.urls import path, reverse

from . import integration_checks, integrations
from .models import IntegrationSettings


def _field_name(name: str) -> str:
    return name.lower()


def build_form(saved: dict[str, str]) -> type[forms.ModelForm]:
    """A form with one box per key (and a 'remove' tick for saved secrets)."""
    declared = {}
    for key in integrations.KEYS:
        locked = bool(integrations.from_environment(key.name))
        notes = [key.help] if key.help else []
        if locked:
            notes.insert(0, "Set in the deployment environment (Vercel), which takes priority.")
        if key.secret:
            if key.name in saved and not locked:
                masked = integrations.masked(saved[key.name])
                notes.insert(0, f"Saved: {masked}. Leave blank to keep it.")
            widget = forms.PasswordInput(
                render_value=False, attrs={"autocomplete": "off", "spellcheck": "false"}
            )
        else:
            widget = forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"})
        declared[_field_name(key.name)] = forms.CharField(
            label=key.label,
            required=False,
            widget=widget,
            disabled=locked,
            initial="" if key.secret else saved.get(key.name, ""),
            help_text=" ".join(notes),
        )
        if key.secret and key.name in saved and not locked:
            declared[f"remove_{_field_name(key.name)}"] = forms.BooleanField(
                label=f"Remove the saved {key.label.lower()}", required=False
            )

    def clean(self):
        data = super(form_class, self).clean()
        url = (data.get("public_site_url") or "").strip()
        if url and not url.startswith(("https://", "http://")):
            self.add_error("public_site_url", "Start with https://")
        number = (data.get("twilio_from_number") or "").strip()
        if number and not number.startswith("+"):
            self.add_error("twilio_from_number", "Use the +1 format, e.g. +16305550100.")
        return data

    form_class = type(
        "IntegrationSettingsForm",
        (forms.ModelForm,),
        {
            **declared,
            "clean": clean,
            "Meta": type("Meta", (), {"model": IntegrationSettings, "fields": []}),
        },
    )
    return form_class


@admin.register(IntegrationSettings)
class IntegrationSettingsAdmin(admin.ModelAdmin):
    change_form_template = "admin/bookings/integrationsettings/change_form.html"

    # Superusers only: these keys can take payments and send mail as the venue.
    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        if not self.has_change_permission(request):
            raise PermissionDenied
        IntegrationSettings.objects.get_or_create(pk=1)
        return HttpResponseRedirect(reverse("admin:bookings_integrationsettings_change", args=[1]))

    def get_form(self, request, obj=None, change=False, **kwargs):
        return build_form(integrations.saved())

    def get_fieldsets(self, request, obj=None):
        groups: dict[str, list[str]] = {}
        saved = integrations.saved()
        for key in integrations.KEYS:
            fields = groups.setdefault(key.service, [])
            fields.append(_field_name(key.name))
            locked = bool(integrations.from_environment(key.name))
            if key.secret and key.name in saved and not locked:
                fields.append(f"remove_{_field_name(key.name)}")
        return [(service, {"fields": fields}) for service, fields in groups.items()]

    def change_view(self, request, object_id, form_url="", extra_context=None):
        IntegrationSettings.objects.get_or_create(pk=1)
        extra = {
            "title": "Integrations",
            "subtitle": None,
            "services": integrations.services_status(),
            "unreadable": bool(integrations.unreadable()),
            "stripe_webhook": request.build_absolute_uri(reverse("stripe_webhook")),
            "twilio_webhook": request.build_absolute_uri(reverse("sms_opt_out")),
            "cron_ready": _cron_ready(),
            "check_url": reverse("admin:bookings_integrationsettings_check"),
            "results": request.session.pop("integration_results", None),
            **(extra_context or {}),
        }
        return super().change_view(request, "1", form_url, extra)

    def save_model(self, request, obj, form, change):
        changes = {}
        for key in integrations.KEYS:
            field = _field_name(key.name)
            if field not in form.cleaned_data or form.fields[field].disabled:
                continue
            value = (form.cleaned_data.get(field) or "").strip()
            if form.cleaned_data.get(f"remove_{field}"):
                changes[key.name] = None
            elif key.secret:
                changes[key.name] = value  # blank keeps the saved value
            else:
                changes[key.name] = value if value else None
        integrations.store(changes)

    def response_change(self, request, obj):
        self.message_user(
            request,
            "Saved. Changes take effect right away. Use “Check connections” to test them.",
            messages.SUCCESS,
        )
        return HttpResponseRedirect(request.path)

    def check_view(self, request):
        if request.method != "POST" or not self.has_change_permission(request):
            raise PermissionDenied
        request.session["integration_results"] = [
            {"service": r.service, "ok": r.ok, "message": r.message}
            for r in integration_checks.run_all()
        ]
        return HttpResponseRedirect(reverse("admin:bookings_integrationsettings_change", args=[1]))

    def get_urls(self):
        return [
            path(
                "check/",
                self.admin_site.admin_view(self.check_view),
                name="bookings_integrationsettings_check",
            ),
            *super().get_urls(),
        ]


def _cron_ready() -> bool:
    from django.conf import settings

    return bool(settings.CRON_SECRET)
