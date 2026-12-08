import mimetypes

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import Storage
from django.utils.deconstruct import deconstructible


@deconstructible
class DatabaseStorage(Storage):
    """Хранит загруженные файлы (аватары, баннеры) в базе данных.

    На Render папка media/ стирается при каждом деплое и перезапуске,
    а Postgres - нет, поэтому картинки сохраняются в нём.
    """

    def _model(self):
        from .models import StoredFile
        return StoredFile

    def _open(self, name, mode="rb"):
        obj = self._model().objects.filter(name=name).first()
        if obj is None:
            raise FileNotFoundError(name)
        return ContentFile(bytes(obj.content), name=name)

    def _save(self, name, content):
        data = b"".join(content.chunks())
        self._model().objects.update_or_create(
            name=name,
            defaults={
                "content": data,
                "content_type": mimetypes.guess_type(name)[0] or "application/octet-stream",
            },
        )
        return name

    def exists(self, name):
        return self._model().objects.filter(name=name).exists()

    def delete(self, name):
        self._model().objects.filter(name=name).delete()

    def size(self, name):
        obj = self._model().objects.filter(name=name).first()
        if obj is None:
            raise FileNotFoundError(name)
        return len(bytes(obj.content))

    def url(self, name):
        return settings.MEDIA_URL + str(name).lstrip("/")
