import os

from django.apps import AppConfig
from django.db.models.signals import post_migrate


def create_first_admin(sender, **kwargs):
    """Birinchi admin paroli .env dagi ADMIN_PASSWORD dan avtomatik yaratiladi."""
    from .models import Password
    from .security import audit, make_password_row

    if Password.objects.filter(role="admin").exists():
        return
    pw = os.environ.get("ADMIN_PASSWORD", "")
    if len(pw) < 12:
        print("XATO: Bazada admin paroli yo'q. .env da ADMIN_PASSWORD (kamida 12 belgi) ni belgilang.")
        return
    make_password_row("Asosiy admin", "admin", pw)
    audit("tizim", "bootstrap_admin", "Birinchi admin paroli .env dan yaratildi")
    print("Birinchi admin paroli .env dagi ADMIN_PASSWORD dan yaratildi.")


class ChatConfig(AppConfig):
    name = "chat"

    def ready(self):
        post_migrate.connect(create_first_admin, sender=self)
