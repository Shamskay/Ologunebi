from django.db import migrations


def backfill_legacy_credit_notes(apps, schema_editor):
    Order = apps.get_model("orders", "Order")
    CreditNote = apps.get_model("orders", "CreditNote")

    existing_order_ids = set(CreditNote.objects.values_list("order_id", flat=True))
    orders = Order.objects.filter(refund_status="refunded").order_by("pk")
    for order in orders:
        if order.pk in existing_order_ids:
            continue
        CreditNote.objects.create(
            order=order,
            number=f"CN-LEGACY-{order.pk}",
            issued_at=order.refunded_at or order.updated_at or order.created_at,
            amount=order.total,
            refund_reference=f"LEGACY-REF-{order.pk}",
            refund_method="legacy",
            processed_by=None,
            note=order.refund_note,
            original_invoice=None,
            original_invoice_number=f"LEGACY-INV-{order.pk}",
            original_invoice_issued_at=None,
        )


class Migration(migrations.Migration):
    dependencies = [
        ("orders", "0011_invoice_creditnote"),
    ]

    operations = [
        migrations.RunPython(backfill_legacy_credit_notes, migrations.RunPython.noop),
    ]