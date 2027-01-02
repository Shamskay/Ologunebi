from django.db import migrations, models

from orders.utils import normalize_phone


def backfill_phone_normalized(apps, schema_editor):
    Order = apps.get_model("orders", "Order")
    for order in Order.objects.all().only("pk", "customer_phone").iterator():
        order.customer_phone_normalized = normalize_phone(order.customer_phone)
        Order.objects.filter(pk=order.pk).update(
            customer_phone_normalized=order.customer_phone_normalized
        )


class Migration(migrations.Migration):
    dependencies = [
        ("orders", "0012_backfill_legacy_credit_notes"),
    ]

    operations = [
        migrations.AddField(
            model_name="order",
            name="customer_phone_normalized",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.CreateModel(
            name="OrderAccessChallenge",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("phone", models.CharField(max_length=20)),
                ("code_hash", models.CharField(max_length=128)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("expires_at", models.DateTimeField()),
                ("attempts", models.PositiveIntegerField(default=0)),
                ("channel", models.CharField(blank=True, max_length=20)),
                (
                    "order",
                    models.ForeignKey(
                        on_delete=models.CASCADE,
                        related_name="access_challenges",
                        to="orders.order",
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at"],
                "indexes": [
models.Index(
                            fields=["order", "phone", "expires_at"],
                            name="orders_orde_order_i_22b77d_idx",
                        ),
                ],
            },
        ),
        migrations.RunPython(backfill_phone_normalized, migrations.RunPython.noop),
    ]