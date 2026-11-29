import pytest
from django.core.management import CommandError, call_command

from streamline.accounts.models import User
from streamline.channels.models import Channel, Follow

pytestmark = pytest.mark.django_db


def seed(capsys) -> str:
    call_command("seed_demo")
    return capsys.readouterr().out.strip()


def test_seeding_twice_keeps_one_of_each_and_changes_the_key(settings, capsys):
    settings.DEMO_PASSWORD = "demo-password-for-tests"
    first, second = seed(capsys), seed(capsys)
    assert first != second and Channel.find_by_stream_key(second).slug == "demo"
    assert Channel.find_by_stream_key(first) is None
    assert (User.objects.count(), Follow.objects.count()) == (2, 1)
    assert Channel.objects.get().follower_count == 1


def test_it_leaves_other_peoples_accounts_alone(settings, django_user_model):
    settings.DEMO_PASSWORD = "demo-password-for-tests"
    django_user_model.objects.create_user(username="demo", password="their-own-password")
    with pytest.raises(CommandError):
        call_command("seed_demo")
    assert not Channel.objects.exists()


def test_it_is_off_without_a_password(settings):
    settings.DEMO_PASSWORD = ""
    with pytest.raises(CommandError):
        call_command("seed_demo")


def test_a_test_channel_has_no_account_anyone_can_use(settings, capsys):
    settings.DEMO_PASSWORD = ""  # As in production.
    call_command("seed_demo", "--test-channel")
    first = capsys.readouterr().out.strip()
    call_command("seed_demo", "--test-channel")
    second = capsys.readouterr().out.strip()
    assert first != second and Channel.find_by_stream_key(second).slug == "demo"
    assert not User.objects.get().has_usable_password()


def test_a_test_channel_never_takes_over_an_account(django_user_model):
    django_user_model.objects.create_user(username="demo", password="their-own-password")
    with pytest.raises(CommandError):
        call_command("seed_demo", "--test-channel")
    assert not Channel.objects.exists()
