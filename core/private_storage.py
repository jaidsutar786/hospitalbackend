from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible


@deconstructible
class PrivateDocumentStorage(FileSystemStorage):
    def __init__(self):
        super().__init__(base_url=None)

    @property
    def location(self):
        return str(settings.PRIVATE_DOCUMENT_ROOT)

    def url(self, name):
        raise ValueError('Private patient documents do not have public URLs.')
