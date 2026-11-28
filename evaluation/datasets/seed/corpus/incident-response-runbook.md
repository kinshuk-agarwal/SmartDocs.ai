# Incident Response Runbook (RB-INC-001)

> Seed evaluation fixture. Northwind Logistics is a fictional company; this document exists only to
> smoke-test the SmartDocs retrieval evaluation pipeline.

Owner: Site Reliability Engineering. Applies to every production service operated by Northwind
Logistics, including the payment platform, the shipment tracking API and the warehouse portal.

## 1. Purpose

This runbook describes how engineers detect, classify, coordinate and close production incidents.
It defines the severity levels, the roles people take during an incident, how and when we
communicate with customers, and what happens after the incident is resolved. Engineers on call are
expected to have read it before their first shift.

## 2. Severity levels

Every incident is assigned a severity as soon as it is declared. The severity can be raised or
lowered at any time by the incident commander as more is learned.

- **SEV1 - critical.** A complete outage of a customer-facing service, data loss, or a confirmed
  security breach. A SEV1 incident must be acknowledged by the on-call engineer within 5 minutes
  and an incident commander must be assigned within 15 minutes.
- **SEV2 - major.** A significant degradation affecting many customers, such as elevated payment
  failures or tracking updates delayed by more than one hour. A SEV2 incident must be acknowledged
  within 15 minutes.
- **SEV3 - minor.** Limited impact with a workaround available. SEV3 incidents are handled during
  business hours and must be acknowledged within 4 hours.
- **SEV4 - cosmetic.** No customer impact. SEV4 issues are tracked as ordinary tickets.

When in doubt, declare the higher severity: downgrading an incident costs nothing, while a late
escalation costs customer trust.

## 3. Roles

The incident commander leads the response, owns all decisions and delegates the work; the
incident commander does not debug. For SEV1 and SEV2 incidents the incident commander is the
on-call engineering manager, or the most senior engineer present until the manager joins.

The communications lead writes every internal and external update so that responders can focus
on the fix. The operations lead coordinates the hands-on investigation and records a timeline of
actions in the incident channel. One person may hold several roles during a SEV3 incident, but
never during a SEV1 incident.

## 4. Escalation

If the on-call engineer does not acknowledge a page, the paging system escalates to the secondary
on-call engineer after 10 minutes and to the engineering manager after 20 minutes. Incidents
involving customer payment data are escalated to the security team immediately, regardless of
severity, and the data protection officer is informed within 24 hours.

## 5. Communication

For SEV1 and SEV2 incidents the communications lead posts the first status page update within
30 minutes of the incident being declared, and further updates at least every 60 minutes until the
incident is resolved. Updates state what is affected, what customers can do, and when the next
update will be posted. Speculation about causes is never published.

## 6. After the incident

A blameless postmortem is required for every SEV1 and SEV2 incident. The postmortem document is
due within 5 business days of resolution and is reviewed in the weekly reliability meeting. It
records the timeline, the root causes, what went well, and action items with named owners and due
dates. Action items from SEV1 postmortems are tracked to completion by the reliability team.

## 7. Tooling

Incidents are declared with the `/incident` command in the chat system, which creates a dedicated
channel and a postmortem draft. Dashboards for every service are linked from the service catalog.
