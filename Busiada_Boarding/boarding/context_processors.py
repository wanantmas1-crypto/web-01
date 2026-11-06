import re

from .models import SitePage, SiteSettings
from .utils import safe_file_url


def photo_highlights(request):
    if request.path != '/':
        return {'photo_highlights': []}

    gallery_page = SitePage.objects.filter(slug='school-gallery').first()
    photos = []

    if gallery_page:
        for image in gallery_page.images.order_by('order', 'uploaded_at'):
            src = image.display_url()
            if src:
                photos.append({
                    'src': src,
                    'alt': image.caption or image.title or 'Busiada Girls School photo',
                })

    return {'photo_highlights': photos}


def site_settings(request):
    try:
        settings = SiteSettings.objects.first()
        if settings:
            settings.principal_image_url = safe_file_url(getattr(settings, 'principal_image', None))
            settings.principal_message_public = re.sub(
                r'<img\b[^>]*>',
                '',
                settings.principal_message or '',
                flags=re.I,
            )
            settings.logo_url = safe_file_url(getattr(settings, 'logo', None))
            settings.phone_number_href = ''.join(
                character for character in settings.phone_number
                if character.isdigit() or character == '+'
            )
            whatsapp_number = settings.whatsapp_number or settings.phone_number
            settings.whatsapp_number_href = ''.join(
                character for character in whatsapp_number
                if character.isdigit()
            )
    except Exception:
        settings = None
    return {'site_settings': settings}
