from django.db import models
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from urllib.parse import parse_qs, urlparse
import os
import hashlib
import time
from .utils import document_upload_to, image_upload_to, safe_file_url, video_upload_to
from .validators import (
    validate_image_file_size, validate_video_file_size, 
    validate_document_file_size, validate_logo_file_size
)

try:
    import bleach
except Exception:
    bleach = None
    
import re

def _basic_sanitize(html):
    # remove script tags
    html = re.sub(r'<script.*?>.*?</script>', '', html, flags=re.I | re.S)
    # remove on* attributes (onclick, onerror, etc.)
    html = re.sub(r'\son\w+\s*=\s*"[^"]*"', '', html, flags=re.I)
    html = re.sub(r"\son\w+\s*=\s*'[^']*'", '', html, flags=re.I)
    # remove javascript: in href/src
    html = re.sub(r'(href|src)\s*=\s*"javascript:[^"]*"', '\1=""', html, flags=re.I)
    html = re.sub(r"(href|src)\s*=\s*'javascript:[^']*'", "\1=''", html, flags=re.I)
    return html

class Inquiry(models.Model):
    name = models.CharField(max_length=100)
    email = models.EmailField()
    phone = models.CharField(max_length=20, blank=True)
    message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name


class SiteSettings(models.Model):
    """Simple singleton-like model to store site-wide settings (logo, tagline).

    Upload path: media/branding/<filename>
    Access in templates via context processor as `site_settings`.
    """
    site_name = models.CharField(max_length=200, default='Busiada Girls Senior School')
    tagline = models.CharField(max_length=255, blank=True, default='Unleash Your Potential')
    phone_number = models.CharField(
        max_length=30,
        blank=True,
        default='+254700000000',
        help_text='School phone number shown in the red contact ribbon. Include the country code for click-to-call.',
    )
    logo = models.ImageField(
        upload_to='branding/', 
        blank=True, 
        null=True, 
        validators=[validate_logo_file_size],
        help_text='Upload a square logo (PNG/SVG) max 2MB into media/branding/'
    )
    principal_name = models.CharField(max_length=200, blank=True, default='Principal Name', help_text='Full name of the principal')
    principal_title = models.CharField(max_length=100, blank=True, default='Principal', help_text='Principal title or position')
    principal_message = models.TextField(blank=True, default='', help_text='Rich text content for the principal message section')
    principal_image = models.ImageField(
        upload_to='principals/', 
        blank=True, 
        null=True, 
        validators=[validate_image_file_size],
        help_text='Upload a principal portrait image (max 5MB, recommended 600x800 px)'
    )

    def __str__(self):
        return 'Site settings'

    def save(self, *args, **kwargs):
        if self.principal_message:
            if bleach:
                allowed_tags = [
                    'p', 'br', 'strong', 'em', 'ul', 'ol', 'li', 'a', 'span', 'div',
                    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'code', 'pre',
                    's', 'u', 'sub', 'sup', 'img', 'figure', 'figcaption'
                ]
                allowed_attrs = {
                    '*': ['class', 'style'],
                    'a': ['href', 'title', 'rel', 'target'],
                    'img': ['src', 'alt', 'width', 'height', 'style'],
                }
                try:
                    self.principal_message = bleach.clean(self.principal_message, tags=allowed_tags, attributes=allowed_attrs, strip=True)
                except Exception:
                    pass
            else:
                try:
                    self.principal_message = _basic_sanitize(self.principal_message)
                except Exception:
                    pass
        super().save(*args, **kwargs)

    class Meta:
        verbose_name = 'Site settings'
        verbose_name_plural = 'Site settings'


class SitePage(models.Model):
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('published', 'Published'),
    ]
    
    slug = models.SlugField(unique=True)
    title = models.CharField(max_length=200)
    category = models.CharField(max_length=100, blank=True, help_text='Optional category or department for this page')
    content = models.TextField(blank=True, null=True)
    # Ordered blocks for flexible page building. Each block is a dict with a `type` and block-specific keys.
    # Example: [{"type": "text", "title": "Intro", "content": "<p>...</p>"}, ...]
    try:
        JSONField = models.JSONField
    except AttributeError:
        # Fallback for very old Django versions (unlikely in this project)
        from django.contrib.postgres.fields import JSONField
        JSONField = JSONField
    sections = JSONField(blank=True, null=True, default=list, help_text='Ordered list of blocks (JSON)')
    stem_learner_population = models.PositiveIntegerField(
        blank=True,
        null=True,
        help_text='Optional learner count shown for the STEM pathway on the Senior School page.',
    )
    social_sciences_learner_population = models.PositiveIntegerField(
        blank=True,
        null=True,
        help_text='Optional learner count shown for the Social Sciences pathway on the Senior School page.',
    )
    featured_image = models.ImageField(
        upload_to='site_pages/', 
        blank=True, 
        null=True,
        validators=[validate_image_file_size]
    )
    background_image = models.ImageField(
        upload_to='site_pages/backgrounds/', 
        blank=True, 
        null=True,
        validators=[validate_image_file_size],
        help_text='Upload a background image for the page (max 5MB).'
    )
    author = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        # sanitize HTML content if bleach is available
        if bleach and self.content:
            allowed_tags = [
                'p', 'br', 'strong', 'em', 'ul', 'ol', 'li', 'a', 'span', 'div',
                'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'code', 'pre',
                's', 'u', 'sub', 'sup', 'table', 'thead', 'tbody', 'tfoot',
                'tr', 'th', 'td', 'caption'
            ]
            allowed_attrs = {
                '*': ['class', 'style'],
                'a': ['href', 'title', 'rel', 'target'],
                'th': ['scope', 'colspan', 'rowspan'],
                'td': ['colspan', 'rowspan'],
            }
            try:
                self.content = bleach.clean(self.content, tags=allowed_tags, attributes=allowed_attrs, strip=True)
            except Exception:
                pass
        elif self.content:
            try:
                self.content = _basic_sanitize(self.content)
            except Exception:
                pass
        super().save(*args, **kwargs)


class HistoryImage(models.Model):
    year = models.CharField(max_length=10)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    image = models.ImageField(upload_to='history/')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.year} - {self.title}"

    class Meta:
        ordering = ['year', 'created_at']


class GalleryCategory(models.Model):
    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=100, unique=True)
    order = models.PositiveIntegerField(default=0)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ['order', 'name']
        verbose_name = 'gallery category'
        verbose_name_plural = 'gallery categories'


class PageImage(models.Model):

    page = models.ForeignKey(SitePage, on_delete=models.CASCADE, related_name='images')
    image = models.ImageField(
        upload_to=image_upload_to,
        validators=[validate_image_file_size]
    )
    external_url = models.URLField(blank=True, null=True, help_text='Optional external image URL (Cloudinary or other CDN)')
    title = models.CharField(max_length=200, blank=True)
    caption = models.CharField(max_length=250, blank=True)
    description = models.TextField(blank=True)
    category = models.ForeignKey(
        GalleryCategory,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name='page_images',
        help_text='Used by the School Gallery filters.',
    )
    order = models.PositiveIntegerField(default=0)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    uploaded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)

    def __str__(self):
        if self.title:
            return f"{self.page.title} - {self.title}"
        return f"Image for {self.page.title}"

    def display_url(self):
        """Return an external URL if provided, otherwise resolve stored file URL."""
        if self.external_url:
            return self.external_url
        try:
            return safe_file_url(self.image)
        except Exception:
            return ''

    class Meta:
        ordering = ['order', 'uploaded_at']
        verbose_name = 'Page image'
        verbose_name_plural = 'Page images'

    def srcset(self):
        """Return a srcset string for templates (if responsive versions exist)."""
        base_name, _ = os.path.splitext(self.image.name)
        sizes = [320, 640, 1200]
        parts = []
        for w in sizes:
            candidate = f"{base_name}_{w}w.jpg"
            if default_storage.exists(candidate):
                parts.append(f"{default_storage.url(candidate)} {w}w")
        if parts:
            return ', '.join(parts)
        return f"{default_storage.url(self.image.name)} {self.image.width}w" if self.image else ''


class PageVideo(models.Model):
    page = models.ForeignKey(SitePage, on_delete=models.CASCADE, related_name='videos')
    video = models.FileField(
        upload_to=video_upload_to,
        validators=[validate_video_file_size],
        blank=True,
        null=True,
    )
    external_url = models.URLField(
        blank=True,
        null=True,
        help_text='Link to a hosted video (for example YouTube or Cloudinary). External videos show as a thumbnail link.',
    )
    thumbnail_url = models.URLField(
        blank=True,
        help_text='Optional thumbnail image URL for non-YouTube links. YouTube thumbnails are generated automatically.',
    )
    title = models.CharField(max_length=200, blank=True)
    caption = models.CharField(max_length=250, blank=True)
    description = models.TextField(blank=True)
    order = models.PositiveIntegerField(default=0)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    uploaded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)

    def __str__(self):
        if self.title:
            return f"{self.page.title} - {self.title}"
        return f"Video for {self.page.title}"

    def display_url(self):
        """Return external video URL if present, otherwise stored file URL."""
        if self.external_url:
            return self.external_url
        try:
            return safe_file_url(self.video)
        except Exception:
            return ''

    @property
    def thumbnail_image_url(self):
        if self.thumbnail_url:
            return self.thumbnail_url
        if not self.external_url:
            return ''

        parsed_url = urlparse(self.external_url)
        hostname = (parsed_url.hostname or '').lower()
        if hostname == 'youtu.be':
            video_id = parsed_url.path.strip('/').split('/')[0]
        elif hostname == 'youtube.com' or hostname.endswith('.youtube.com'):
            if parsed_url.path == '/watch':
                video_id = parse_qs(parsed_url.query).get('v', [''])[0]
            elif parsed_url.path.startswith(('/embed/', '/shorts/')):
                video_id = parsed_url.path.split('/')[2]
            else:
                video_id = ''
        else:
            video_id = ''

        if video_id and re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
            return f'https://img.youtube.com/vi/{video_id}/hqdefault.jpg'
        return ''

    def clean(self):
        super().clean()
        if not self.external_url and not self.video:
            raise ValidationError({
                'video': 'Upload a video file or provide a video link.',
            })
        if self.external_url and self.video:
            raise ValidationError({
                'external_url': 'Use either a video link or an uploaded file, not both.',
            })

    class Meta:
        ordering = ['order', 'uploaded_at']
        verbose_name = 'Page video'
        verbose_name_plural = 'Page videos'


class Document(models.Model):
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    file = models.FileField(
        upload_to=document_upload_to,
        validators=[validate_document_file_size]
    )
    external_url = models.URLField(blank=True, null=True, help_text='Optional external document URL (Cloudinary or other CDN)')
    page = models.ForeignKey(SitePage, on_delete=models.CASCADE, related_name='documents', null=True, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    uploaded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)

    def __str__(self):
        return self.title

    def display_url(self):
        if self.external_url:
            return self.external_url
        try:
            return safe_file_url(self.file)
        except Exception:
            return ''

    class Meta:
        ordering = ['-uploaded_at']
        verbose_name = 'Document'
        verbose_name_plural = 'Documents'

class Announcement(models.Model):
    title = models.CharField(max_length=200)
    subtitle = models.CharField(max_length=255, blank=True)
    category = models.CharField(max_length=100, blank=True, default='General')
    content = models.TextField()
    image = models.ImageField(
        upload_to='announcements/', 
        blank=True, 
        null=True,
        validators=[validate_image_file_size]
    )
    date = models.DateField(auto_now_add=True)
    event_date = models.DateTimeField(blank=True, null=True, help_text='Optional countdown date for events')
    is_live_event = models.BooleanField(default=False)
    event_start = models.DateTimeField(blank=True, null=True, help_text='Start time for live events')
    event_end = models.DateTimeField(blank=True, null=True, help_text='End time for live events')
    event_location = models.CharField(max_length=255, blank=True, help_text='Optional location for the event')
    event_link = models.URLField(blank=True, help_text='Optional live event or registration link')
    video_url = models.URLField(blank=True, help_text='Optional video or livestream URL')
    document_link = models.URLField(blank=True, help_text='Optional external document link')
    document_label = models.CharField(max_length=200, blank=True, help_text='Optional label for the document link')
    is_active = models.BooleanField(default=True)
    is_featured = models.BooleanField(default=False)
    is_important = models.BooleanField(default=False)
    cta_text = models.CharField(max_length=80, blank=True, help_text='Optional CTA label')
    cta_link = models.URLField(blank=True, help_text='Optional CTA link')

    def __str__(self):
        return self.title

    class Meta:
        ordering = ['-date']


class Leadership(models.Model):
    """School leadership structure with role categories and members."""
    ROLE_CATEGORY_CHOICES = [
        ('board', 'Board of Management'),
        ('principal', 'Principal'),
        ('deputy-academic', 'Deputy Principal - Academic'),
        ('deputy-admin', 'Deputy Principal - Administration'),
        ('senior-master', 'Senior Master'),
        ('boarding-masters', 'Boarding Masters'),
        ('department-heads', 'Department Heads'),
        ('student-leaders', 'Student Leaders'),
        ('additional-leadership', 'Additional Leadership'),
    ]
    
    COLOR_CHOICES = [
        ('amber', 'Gold/Amber'),
        ('blue', 'Blue'),
        ('teal', 'Teal'),
        ('emerald', 'Emerald'),
        ('yellow', 'Yellow/Orange'),
        ('purple', 'Purple/Violet'),
        ('slate', 'Slate'),
    ]

    role_category = models.CharField(max_length=100, choices=ROLE_CATEGORY_CHOICES, help_text='Leadership role category')
    position = models.CharField(max_length=200, help_text='Position title (e.g., "Chairman", "Principal", "Head of Science")')
    name = models.CharField(max_length=200, help_text='Full name of the leader')
    description = models.CharField(max_length=255, blank=True, help_text='Optional position description or department')
    portrait = models.ImageField(
        upload_to='leadership/',
        blank=True,
        null=True,
        validators=[validate_image_file_size],
        help_text='Optional approved portrait. Active leadership entries are published on the School Leadership page.',
    )
    order = models.PositiveIntegerField(default=0, help_text='Sort order within role category')
    color_scheme = models.CharField(max_length=50, choices=COLOR_CHOICES, default='slate', help_text='Card color gradient')
    is_active = models.BooleanField(default=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.name} - {self.position}"

    class Meta:
        ordering = ['role_category', 'order', 'name']
        verbose_name = 'Leadership member'
        verbose_name_plural = 'Leadership members'
        indexes = [
            models.Index(fields=['role_category', 'order']),
            models.Index(fields=['is_active']),
        ]

from django.db.models.signals import post_save
from django.dispatch import receiver
from .image_utils import generate_responsive_versions
from .utils import document_upload_to, image_upload_to, video_upload_to, anthem_audio_upload_to


class SchoolAnthem(models.Model):
    """School anthem with lyrics and audio file for admin upload."""
    title = models.CharField(max_length=200, default='School Anthem')
    lyrics = models.TextField(blank=True, help_text='Full lyrics of the school anthem (supports HTML formatting)')
    audio_file = models.FileField(
        upload_to=anthem_audio_upload_to,
        blank=True,
        null=True,
        help_text='Upload MP3 or other audio format (recommended: MP3, WAV, OGG)'
    )
    uploaded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title

    class Meta:
        verbose_name = 'School anthem'
        verbose_name_plural = 'School anthem'

    def save(self, *args, **kwargs):
        # sanitize HTML content in lyrics if bleach is available
        if bleach and self.lyrics:
            allowed_tags = [
                'p', 'br', 'strong', 'em', 'ul', 'ol', 'li', 'span', 'div',
                'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'code', 'pre',
                's', 'u', 'sub', 'sup'
            ]
            allowed_attrs = {
                '*': ['class', 'style'],
            }
            try:
                self.lyrics = bleach.clean(self.lyrics, tags=allowed_tags, attributes=allowed_attrs, strip=True)
            except Exception:
                pass
        elif self.lyrics:
            try:
                self.lyrics = _basic_sanitize(self.lyrics)
            except Exception:
                pass
        super().save(*args, **kwargs)


@receiver(post_save, sender=PageImage)
def generate_image_sizes(sender, instance, **kwargs):
    try:
        generate_responsive_versions(instance.image)
    except Exception:
        pass
