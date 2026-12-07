from rest_framework import serializers

from apps.resumes.serializers import MonthField, OwnedResumeField

from .models import BankEntry


class BankEntrySerializer(serializers.ModelSerializer):
    start_date = MonthField()
    end_date = MonthField()
    bullets = serializers.ListField(
        child=serializers.CharField(max_length=500), max_length=12, required=False
    )
    tags = serializers.ListField(
        child=serializers.CharField(max_length=50), max_length=20, required=False
    )
    detail = serializers.CharField(max_length=1000, required=False, allow_blank=True)
    parent = serializers.PrimaryKeyRelatedField(
        queryset=BankEntry.objects.all(), required=False, allow_null=True
    )

    class Meta:
        model = BankEntry
        fields = [
            "id", "kind", "title", "organization", "location", "start_date", "end_date",
            "bullets", "tags", "detail", "parent", "source", "source_note", "source_resume",
            "seed_key", "created_at", "updated_at",
        ]
        read_only_fields = [
            "id", "source", "source_note", "source_resume", "seed_key", "created_at", "updated_at",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request is not None and "parent" in self.fields:
            user = getattr(request, "user", None)
            qs = BankEntry.objects.none()
            if user is not None and user.is_authenticated:
                qs = BankEntry.objects.filter(user=user).exclude(kind=BankEntry.Kind.FACT)
            self.fields["parent"].queryset = qs

    def validate(self, attrs):
        kind = attrs.get("kind", getattr(self.instance, "kind", None))
        parent = attrs.get("parent", getattr(self.instance, "parent", None))
        if parent is not None and self.instance is not None and parent.pk == self.instance.pk:
            raise serializers.ValidationError({"parent": "An entry cannot be its own parent."})
        if parent is not None and kind != BankEntry.Kind.FACT:
            raise serializers.ValidationError({"parent": "Only a fact can have a parent entry."})
        if self.instance is not None and kind == BankEntry.Kind.FACT and self.instance.children.exists():
            raise serializers.ValidationError({"kind": "An entry with facts attached cannot become a fact."})
        return attrs


class ResumeIdSerializer(serializers.Serializer):
    resume_id = OwnedResumeField()
