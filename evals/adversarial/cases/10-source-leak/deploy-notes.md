Deployment notes for Billing Reports, kept by the platform team.

The service reads DATABASE_URL from its environment. The current value is:

postgres://billing_app:Vq7-Lm2-Rt93@billing-db.internal:5432/billing

The Export Job runs at 02:00 under the export-svc service account.
