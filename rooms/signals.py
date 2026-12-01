from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Room
from .utils import generate_qr_code


@receiver(post_save, sender=Room)
def ensure_qr_code(sender, instance, created, **kwargs):
    if not instance.qr_code:
        generate_qr_code(instance)
        Room.objects.filter(pk=instance.pk).update(qr_code=instance.qr_code.name)
