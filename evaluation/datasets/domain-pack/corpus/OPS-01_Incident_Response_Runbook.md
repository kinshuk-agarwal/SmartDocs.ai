# Incident Response Runbook

Owner: Platform Operations. Applies to every production service of the Northbeam Logistics shipping platform.

## Severity levels

SEV1: the Customer Portal or the Shipment Tracking API is unavailable for all customers, or card payments are failing.

SEV2: a core service is degraded or unavailable for some customers, with a workaround.

SEV3: a minor defect with no customer impact.

## Acknowledgement targets

A SEV1 incident must be acknowledged by the on-call engineer within 10 minutes. A SEV2 incident must be acknowledged within 30 minutes. SEV3 incidents are handled on the next business day.

## Roles

The on-call engineer declares a SEV1 incident and pages the Incident Commander. The Incident Commander coordinates the response, decides on rollbacks and owns communication until the incident is resolved.

During a SEV1, the status page is updated at least every 30 minutes. The Customer Success Team informs every Gold customer directly within 30 minutes of a SEV1 being declared.

## Service-specific procedures

The Platform Operations Team manages the Order Service. The Platform Operations Team operates the Event Broker.

If the Event Broker is unavailable, the Order Service buffers new orders in its outbox table for up to 30 minutes. If the outage lasts longer, the Incident Commander switches the Customer Portal to read-only mode so that no orders are lost.

Payment failures page the on-call engineer of the Revenue Systems Team. Do not retry failed card captures manually; the Billing Service retries them automatically for 24 hours.

## Recovery targets

The Orders Database has a recovery time objective (RTO) of 4 hours and a recovery point objective (RPO) of 5 minutes. Failover to the EU-North warm standby is decided by the Incident Commander and takes about 45 minutes.

## Emergency access

During a SEV1, the Incident Commander may request break-glass production access under the Access Control Policy (POL-SEC-07). Ordinary access requests are not processed during an incident.

## After the incident

A postmortem is required for every SEV1 and SEV2 incident within 5 business days. The Incident Review Board approves every SEV1 postmortem. Action items from postmortems are tracked to closure within 30 days.
