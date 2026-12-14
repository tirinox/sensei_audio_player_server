# Temporary admin until the custom one is built
from django.contrib import admin

from .models import AiAnswer, Chapter, Segment, Student, Textbook, Track


@admin.register(Textbook)
class TextbookAdmin(admin.ModelAdmin):
    list_display = ['title', 'order']


@admin.register(Chapter)
class ChapterAdmin(admin.ModelAdmin):
    list_display = ['title', 'textbook', 'order']
    list_filter = ['textbook']


class SegmentInline(admin.TabularInline):
    model = Segment
    extra = 0


@admin.register(Track)
class TrackAdmin(admin.ModelAdmin):
    list_display = ['title', 'chapter', 'order', 'length', 'source']
    list_filter = ['chapter__textbook']
    search_fields = ['title', 'source']
    inlines = [SegmentInline]


@admin.register(Student)
class StudentAdmin(admin.ModelAdmin):
    list_display = ['name', 'code', 'is_active']
    filter_horizontal = ['textbooks', 'tracks', 'favorites']


@admin.register(AiAnswer)
class AiAnswerAdmin(admin.ModelAdmin):
    list_display = ['segment', 'kind', 'language', 'model', 'created']
    list_filter = ['kind', 'language', 'model']
    raw_id_fields = ['segment']
