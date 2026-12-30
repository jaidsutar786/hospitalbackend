from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.db.models import Q


class EmailOrUsernameBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        identifier = username or kwargs.get('identifier')
        if not identifier or password is None:
            return None

        user_model = get_user_model()
        try:
            user = user_model.objects.get(
                Q(email__iexact=identifier) | Q(profile__username__iexact=identifier)
            )
        except user_model.DoesNotExist:
            return super().authenticate(request, username=identifier, password=password)
        except user_model.MultipleObjectsReturned:
            user_model().set_password(password)
            return None

        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
