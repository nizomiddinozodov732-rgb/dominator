from django.urls import path

from . import panel, views

urlpatterns = [
    path("", views.chat_view, name="chat"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("theme/", views.theme_view, name="theme"),
    path("history/", views.history_view, name="history"),
    path("send/", views.send_view, name="send"),
    path("message/<int:pk>/delete/", views.delete_view, name="message_delete"),
    path("api/ice/", views.ice_view, name="ice"),
    path("uploads/stickers/<str:name>", views.sticker_view, name="sticker_file"),
    path("uploads/<str:name>", views.upload_view, name="upload_file"),

    # Admin panel. Foydalanuvchilar uchun faqat block/unblock/kick/mute/unmute (yaratish, tahrirlash, o'chirish YO'Q)
    path("panel/", panel.dashboard, name="panel_dashboard"),
    path("panel/roles/", panel.roles, name="panel_roles"),
    path("panel/users/", panel.users, name="panel_users"),
    path("panel/users/<int:sid>/<str:action>/", panel.user_action, name="panel_user_action"),
    path("panel/passwords/", panel.passwords, name="panel_passwords"),
    path("panel/passwords/new/", panel.password_form, name="panel_password_new"),
    path("panel/passwords/<int:pk>/edit/", panel.password_form, name="panel_password_edit"),
    path("panel/passwords/<int:pk>/toggle/", panel.password_toggle, name="panel_password_toggle"),
    path("panel/passwords/<int:pk>/delete/", panel.password_delete, name="panel_password_delete"),
    path("panel/messages/", panel.messages_list, name="panel_messages"),
    path("panel/messages/new/", panel.message_form, name="panel_message_new"),
    path("panel/messages/<int:pk>/edit/", panel.message_form, name="panel_message_edit"),
    path("panel/messages/<int:pk>/delete/", panel.message_delete, name="panel_message_delete"),
    path("panel/stickers/", panel.stickers, name="panel_stickers"),
    path("panel/stickers/new/", panel.sticker_form, name="panel_sticker_new"),
    path("panel/stickers/<int:pk>/rename/", panel.sticker_rename, name="panel_sticker_rename"),
    path("panel/stickers/<int:pk>/image/", panel.sticker_image, name="panel_sticker_image"),
    path("panel/stickers/<int:pk>/delete/", panel.sticker_delete, name="panel_sticker_delete"),
    path("panel/files/", panel.files, name="panel_files"),
    path("panel/files/new/", panel.file_new, name="panel_file_new"),
    path("panel/files/<int:pk>/rename/", panel.file_rename, name="panel_file_rename"),
    path("panel/files/<int:pk>/replace/", panel.file_replace, name="panel_file_replace"),
    path("panel/files/<int:pk>/delete/", panel.file_delete, name="panel_file_delete"),
    path("panel/settings/", panel.settings_view, name="panel_settings"),
    path("panel/audit/", panel.audit_view, name="panel_audit"),  # faqat o'qiladi
]
