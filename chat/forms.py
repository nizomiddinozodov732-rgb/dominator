import re

from django import forms
from django.utils import timezone

from . import security as sec
from .models import Password

INPUT = {"class": "input"}


class PasswordForm(forms.Form):
    label = forms.CharField(label="Izoh (kimga berilgani)", max_length=80, widget=forms.TextInput(INPUT))
    role = forms.ChoiceField(label="Rol", choices=[("user", "Oddiy foydalanuvchi (ism so'raladi)"), ("admin", "Admin")],
                             widget=forms.Select({"class": "select"}))
    password = forms.CharField(label="Parol", required=False, max_length=128,
                               widget=forms.TextInput({**INPUT, "autocomplete": "off"}))
    expires_at = forms.DateTimeField(label="Amal qilish muddati (ixtiyoriy)", required=False,
                                     input_formats=["%Y-%m-%dT%H:%M"],
                                     widget=forms.DateTimeInput({**INPUT, "type": "datetime-local"}, format="%Y-%m-%dT%H:%M"))
    blocked = forms.BooleanField(label="Bloklangan", required=False)

    def __init__(self, *a, instance=None, me_pid=None, **k):
        self.instance, self.me_pid, self.revoke = instance, me_pid, False
        if instance:
            k["initial"] = {"label": instance.label, "role": instance.role, "blocked": instance.blocked,
                            "expires_at": timezone.localtime(instance.expires_at).replace(tzinfo=None) if instance.expires_at else None}
        super().__init__(*a, **k)
        if instance:
            self.fields["password"].label = "Yangi parol (ixtiyoriy)"
        else:
            del self.fields["blocked"]

    def clean_label(self):
        t = sec.clean_name(self.cleaned_data["label"])
        if not t or re.search(r"[<>]", t):
            raise forms.ValidationError("Izoh 1–80 belgi bo'lishi va < > belgilarisiz bo'lishi kerak")
        return t

    def clean(self):
        cd = super().clean()
        if self.errors:
            return cd
        inst, role, pw = self.instance, cd["role"], cd.get("password") or ""
        expires, blocked = cd.get("expires_at"), cd.get("blocked", False)
        if expires and timezone.is_naive(expires):
            expires = timezone.make_aware(expires)
            cd["expires_at"] = expires
        is_self = bool(inst and inst.pk == self.me_pid)
        if not inst:
            err = sec.validate_password_text(pw, role)
            if err:
                raise forms.ValidationError(err)
            if expires and expires <= timezone.now():
                raise forms.ValidationError("Amal qilish muddati kelajakda bo'lishi kerak")
        else:
            if role != inst.role:
                if is_self:
                    raise forms.ValidationError("O'zingiz kirgan parolning rolini o'zgartirib bo'lmaydi")
                if role == "admin" and not pw:
                    raise forms.ValidationError("Admin roliga o'tkazishda yangi parol bering (kamida 12 belgi)")
                self.revoke = True
            if pw:
                err = sec.validate_password_text(pw, role)
                if err:
                    raise forms.ValidationError(err)
                self.revoke = True
            if blocked and not inst.blocked:
                if is_self:
                    raise forms.ValidationError("O'zingiz kirgan parolni bloklab bo'lmaydi")
                self.revoke = True
            if is_self and expires and expires <= timezone.now():
                raise forms.ValidationError("O'zingiz kirgan parolni muddati o'tgan qilib bo'lmaydi")
            stays_admin = role == "admin" and not blocked and (not expires or expires > timezone.now())
            if inst.role == "admin" and not stays_admin and sec.active_admin_count(inst.pk) == 0:
                raise forms.ValidationError("Oxirgi admin parolini o'zgartirib bo'lmaydi")
        if pw:
            clash = Password.objects.filter(lookup=sec.lookup_of(pw))
            if inst:
                clash = clash.exclude(pk=inst.pk)
            if clash.exists():
                raise forms.ValidationError("Bu parol band")
        return cd

    def save(self):
        from django.contrib.auth.hashers import make_password
        cd, inst = self.cleaned_data, self.instance
        pw = cd.get("password") or ""
        if not inst:
            return sec.make_password_row(cd["label"], cd["role"], pw, cd.get("expires_at"))
        inst.label, inst.role, inst.expires_at, inst.blocked = cd["label"], cd["role"], cd.get("expires_at"), cd.get("blocked", False)
        if pw:
            inst.hash, inst.lookup = make_password(pw), sec.lookup_of(pw)
            inst.is_shared = False if inst.role == "admin" else inst.is_shared
        inst.save()
        return inst


class RolePasswordForm(forms.Form):
    password = forms.CharField(label="Yangi parol", max_length=128, widget=forms.TextInput({**INPUT, "autocomplete": "off"}))

    def __init__(self, *a, role, target, **k):
        self.role, self.target = role, target
        super().__init__(*a, **k)
        self.fields["password"].widget.attrs["placeholder"] = f"Kamida {12 if role == 'admin' else 8} belgi"

    def clean_password(self):
        pw = self.cleaned_data["password"]
        err = sec.validate_password_text(pw, self.role)
        if err:
            raise forms.ValidationError(err)
        clash = Password.objects.filter(lookup=sec.lookup_of(pw))
        if self.target:
            clash = clash.exclude(pk=self.target.pk)
        if clash.exists():
            raise forms.ValidationError("Bu parol band")
        return pw


class AdminMessageForm(forms.Form):
    text = forms.CharField(label="Matn", widget=forms.Textarea({"class": "textarea", "rows": 4}), max_length=10000)

    def clean_text(self):
        t = sec.clean_text(self.cleaned_data["text"], sec.max_message_len())
        if not t:
            raise forms.ValidationError(f"Xabar matni 1–{sec.max_message_len()} belgi bo'lishi kerak")
        return t


class NameForm(forms.Form):
    name = forms.CharField(label="Nomi", max_length=100, widget=forms.TextInput(INPUT))

    def clean_name(self):
        t = sec.clean_name(self.cleaned_data["name"])
        if not t or re.search(r"[<>]", t):
            raise forms.ValidationError("Nom 1–80 belgi bo'lishi va < > belgilarisiz bo'lishi kerak")
        return t


class StickerCreateForm(NameForm):
    image = forms.FileField(label="Rasm (png/webp/gif/jpg, 1 MB gacha)", widget=forms.ClearableFileInput({"class": "input", "accept": ".png,.webp,.gif,.jpg,.jpeg"}))


class ImageForm(forms.Form):
    image = forms.FileField(label="Yangi rasm (png/webp/gif/jpg, 1 MB gacha)", widget=forms.ClearableFileInput({"class": "input", "accept": ".png,.webp,.gif,.jpg,.jpeg"}))


class FileForm(forms.Form):
    file = forms.FileField(label="Fayl", widget=forms.ClearableFileInput({"class": "input"}))


class SettingsForm(forms.Form):
    max_file_mb = forms.IntegerField(label=sec.SETTING_DEFS["max_file_mb"][1], min_value=1, max_value=50, widget=forms.NumberInput(INPUT))
    allowed_exts = forms.CharField(label=sec.SETTING_DEFS["allowed_exts"][1], widget=forms.TextInput(INPUT))
    max_message_len = forms.IntegerField(label=sec.SETTING_DEFS["max_message_len"][1], min_value=100, max_value=10000, widget=forms.NumberInput(INPUT))

    def clean_allowed_exts(self):
        lst = [x.strip().lower().lstrip(".") for x in self.cleaned_data["allowed_exts"].split(",") if x.strip()]
        if not lst or any(x != "*" and not re.fullmatch(r"[a-z0-9]{1,10}", x) for x in lst):
            raise forms.ValidationError("Kengaytmalar noto'g'ri. * yoki vergul bilan: png,pdf,docx")
        return "*" if "*" in lst else ",".join(dict.fromkeys(lst))
