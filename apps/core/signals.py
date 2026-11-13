"""
Удаление файлов вместе с записями.

Django не удаляет файл с диска при удалении записи или замене файла в
FileField — вложения и старые фото оставались в media навсегда (в т.ч.
доступными по ссылке, .full-review S-H1). Удаляем после коммита транзакции,
чтобы откат не оставил запись без файла.
"""
import contextlib

import structlog
from django.db import transaction
from django.db.models.signals import post_delete, pre_save
from django.dispatch import receiver

from .models import Animal, Attachment

logger = structlog.get_logger(__name__)


def _delete_file_on_commit(fieldfile):
    if not fieldfile:
        return
    with contextlib.suppress(Exception):  # дескриптор мог быть уже закрыт — удалению это не мешает
        fieldfile.close()  # открытый дескриптор (валидатор/чтение) мешает удалению на Windows
    _delete_name_on_commit(fieldfile.storage, fieldfile.name)


def _delete_name_on_commit(storage, name):
    def _delete():
        try:
            storage.delete(name)
        except Exception as exc:  # файл уже удалён/хранилище недоступно — запись важнее
            logger.warning("media_file_delete_failed", file=name, error=str(exc))

    transaction.on_commit(_delete)


@receiver(post_delete, sender=Attachment)
def delete_attachment_file(sender, instance, **kwargs):
    _delete_file_on_commit(instance.file)


@receiver(post_delete, sender=Animal)
def delete_animal_photo(sender, instance, **kwargs):
    _delete_file_on_commit(instance.photo)


@receiver(pre_save, sender=Animal)
def delete_replaced_animal_photo(sender, instance, **kwargs):
    if instance._state.adding:  # pk (UUID) задан ещё до первой записи — новое животное узнаём так
        return
    old = Animal.objects.filter(pk=instance.pk).values_list("photo", flat=True).first()
    if old and old != (instance.photo.name if instance.photo else ""):
        _delete_name_on_commit(instance.photo.storage, old)
