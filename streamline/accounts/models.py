from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """Custom user model, defined before the first migration so it can evolve."""
