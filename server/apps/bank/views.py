from django.conf import settings
from django.db import transaction
from django.db.models import Case, IntegerField, Value, When
from drf_spectacular.utils import extend_schema, extend_schema_view, inline_serializer
from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.response import Response

from apps.demo.quotas import check_guest_write
from apps.resumes.throttles import WriteRateThrottle

from .from_resume import entries_from_resume
from .models import BankEntry
from .serializers import BankEntrySerializer, ResumeIdSerializer

_KIND_RANK = Case(
    *[When(kind=k, then=Value(i)) for i, k in enumerate(BankEntry.KIND_ORDER)],
    default=Value(len(BankEntry.KIND_ORDER)),
    output_field=IntegerField(),
)

_ErrorBody = inline_serializer(
    "BankError", {"code": serializers.CharField(), "detail": serializers.CharField()}
)


def _full_response():
    return Response(
        {"code": "bank_full", "detail": f"Your bank is full ({settings.BANK_MAX_ENTRIES} entries). Delete one first."},
        status=400,
    )


def _fill(user, resume):
    room = max(settings.BANK_MAX_ENTRIES - BankEntry.objects.filter(user=user).count(), 0)
    entries = entries_from_resume(resume)[:room]
    return BankEntry.objects.bulk_create(entries)


@extend_schema_view(
    list=extend_schema(operation_id="bank_entries_list", tags=["bank"]),
    create=extend_schema(
        operation_id="bank_entries_create", tags=["bank"], responses={201: BankEntrySerializer, 400: _ErrorBody}
    ),
    retrieve=extend_schema(operation_id="bank_entries_retrieve", tags=["bank"]),
    partial_update=extend_schema(operation_id="bank_entries_partial_update", tags=["bank"]),
    destroy=extend_schema(operation_id="bank_entries_destroy", tags=["bank"]),
)
class BankEntryViewSet(viewsets.ModelViewSet):
    """The authenticated user's experience bank, scoped to request.user (cross-user access is 404)."""

    serializer_class = BankEntrySerializer
    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [WriteRateThrottle]
    http_method_names = ["get", "post", "patch", "delete"]  # no PUT
    pagination_class = None

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return BankEntry.objects.none()
        return (
            BankEntry.objects.filter(user=self.request.user)
            .annotate(kind_rank=_KIND_RANK)
            .order_by("kind_rank", "position", "created_at")
        )

    def create(self, request, *args, **kwargs):
        with transaction.atomic():
            # Serialize concurrent creates and edits so the cap can't be passed, and so the parent rules (a parent
            # exists, is the user's, and is never a fact) are checked and saved as one step, as in `update`.
            type(request.user).objects.select_for_update().get(pk=request.user.pk)
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            check_guest_write(request.user)
            existing = BankEntry.objects.filter(user=request.user)
            if existing.count() >= settings.BANK_MAX_ENTRIES:
                return _full_response()
            last = existing.order_by("-position").values_list("position", flat=True).first()
            serializer.save(
                user=request.user,
                source=BankEntry.Source.EDITED,
                position=(last + 1) if last is not None else 0,
            )
        return Response(serializer.data, status=201)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        check_guest_write(request.user)
        with transaction.atomic():
            # Serialize concurrent edits so the parent rules (a parent is never a fact, no cycles)
            # are checked and saved as one step.
            type(request.user).objects.select_for_update().get(pk=request.user.pk)
            instance = self.get_object()
            serializer = self.get_serializer(instance, data=request.data, partial=partial)
            serializer.is_valid(raise_exception=True)
            serializer.save(source=BankEntry.Source.EDITED)
        return Response(serializer.data)

    def perform_destroy(self, instance):
        # Never blocked by the guest storage cap: deleting is how a guest frees space. Takes the same user-row lock as
        # create and update, so a parent can't be deleted between a create's parent check and its save.
        with transaction.atomic():
            type(self.request.user).objects.select_for_update().get(pk=self.request.user.pk)
            instance.delete()


@extend_schema(
    operation_id="bank_fill_from_resume",
    request=ResumeIdSerializer,
    responses={201: BankEntrySerializer(many=True), 409: _ErrorBody},
    tags=["bank"],
)
@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
@throttle_classes([WriteRateThrottle])
def fill_from_resume(request):
    """Copy a resume into an empty bank (no AI)."""
    body = ResumeIdSerializer(data=request.data, context={"request": request})
    body.is_valid(raise_exception=True)
    check_guest_write(request.user)
    with transaction.atomic():
        type(request.user).objects.select_for_update().get(pk=request.user.pk)
        if BankEntry.objects.filter(user=request.user).exists():
            return Response(
                {"code": "bank_not_empty", "detail": "Your bank already has entries. Replace it instead."},
                status=409,
            )
        created = _fill(request.user, body.validated_data["resume_id"])
    return Response(BankEntrySerializer(created, many=True).data, status=201)


@extend_schema(
    operation_id="bank_replace_from_resume",
    request=ResumeIdSerializer,
    responses={201: BankEntrySerializer(many=True)},
    tags=["bank"],
)
@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
@throttle_classes([WriteRateThrottle])
def replace_from_resume(request):
    """Delete every bank entry, then copy a resume in (one transaction)."""
    body = ResumeIdSerializer(data=request.data, context={"request": request})
    body.is_valid(raise_exception=True)
    with transaction.atomic():
        type(request.user).objects.select_for_update().get(pk=request.user.pk)
        BankEntry.objects.filter(user=request.user).delete()
        # The guest storage cap is checked after the delete, so a guest over it because of their bank can still
        # replace the bank with a smaller one; a refusal rolls the delete back.
        check_guest_write(request.user)
        created = _fill(request.user, body.validated_data["resume_id"])
    return Response(BankEntrySerializer(created, many=True).data, status=201)
