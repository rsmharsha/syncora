"""Sample support tickets.

SCENARIO_TICKETS - what a real user would write when each failure scenario hits them.
    They are deliberately vague: users describe symptoms, not causes, sometimes
    with a wrong guess ("did you release an update?"). The priority is what the
    user picked in the portal - triage may change it.

load_history() - three older tickets (a how-to question, a machine-down request
    that missed its response SLA overnight, and an enhancement waiting on the
    customer), so the queue has some realistic history. They are built through
    the normal tickets API, so the same rules and SLA maths apply.
"""
from datetime import datetime

from syncora import tickets

PLANNER = "Priya Nair (Parts Planner, Central Warehouse Pune)"
PRICING = "Meera Joshi (Pricing Analyst, Vindhya Earthmovers HQ)"

SCENARIO_TICKETS = {
    1: dict(
        reporter=PLANNER, priority="P2",
        subject="Order suggestions almost doubled overnight",
        description=(
            "Hi team,\n\n"
            "This morning's suggested orders look far too high - nearly double what we normally see, "
            "across most parts and dealers. Our buyers were about to release purchase orders to "
            "suppliers and we have put them on hold.\n\n"
            "Nothing has changed on our side as far as I know. Did you release an update last night?\n"
            "We need to place POs this week, please check urgently.\n\nThanks, Priya")),
    2: dict(
        reporter="Rahul Mehta (Parts Manager, Capital Earthmovers - Delhi dealer)", priority="P3",
        subject="Big oil filter sale not showing in Syncora",
        description=(
            "Hello,\n\n"
            "On 30 Nov we sold 60 oil filters to a fleet customer, but Syncora doesn't seem to know "
            "about it. Our stock is now very low and the system is not suggesting a bigger order - "
            "the numbers look the same as before.\n\n"
            "Is it something our counter staff did wrong when billing? Please advise.\n\nRegards, Rahul")),
    3: dict(
        reporter="Sunita Sharma (Store In-charge, Pink City Machinery - Jaipur dealer)", priority="P3",
        subject="Syncora asking us to order 500 bucket teeth??",
        description=(
            "Hi,\n\n"
            "Syncora is telling us to order 500 bucket teeth (BKT-TTH-001). We sell maybe 30-40 a "
            "month! I nearly approved it before I noticed.\n\n"
            "I spoke to the Delhi dealer and they are seeing the same thing. Is the system broken?\n\nSunita")),
    4: dict(
        reporter=PLANNER, priority="P3",
        subject="New oil filter FLT-OIL-002 - no orders being suggested",
        description=(
            "Hi team,\n\n"
            "Our new oil filter FLT-OIL-002 (the improved version of the old one) went live in SAP this "
            "week. Syncora shows zero forecast and is not suggesting orders for it anywhere, so dealers "
            "will run out soon.\n\n"
            "The old filter still seems to have normal demand. Why is the new one being ignored?\n\nThanks, Priya")),
    5: dict(
        reporter=PRICING, priority="P1",
        subject="URGENT - prices completely wrong for some parts",
        description=(
            "Team,\n\n"
            "A dealer just called saying the hydraulic gear pump is showing at under ₹2,000 in today's "
            "price list. It is normally close to ₹2 lakh! I'm not sure which other parts are affected.\n\n"
            "Dealers can see these prices and some may already have quoted customers. "
            "Please treat this as top priority.\n\nMeera")),
    6: dict(
        reporter=PRICING, priority="P2",
        subject="Seal kit price change not reaching our ERP",
        description=(
            "Hi,\n\n"
            "Our supplier raised the price of the cylinder seal kit (SEL-KIT-001) and we updated the cost "
            "in SAP. Syncora's price list shows the new price, but our ERP still has the old one, so dealers "
            "are being invoiced at the old rate.\n\n"
            "Did last night's export run? Other prices look OK.\n\nMeera")),
}


def _at(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M")


def load_history() -> list[str]:
    """Create the three historical tickets. Returns their ids."""
    # 1) How-to question: triaged down to P4, answered with a KB article, closed. Both SLAs met.
    t1 = tickets.create_ticket(
        PLANNER, "How is the suggested order quantity worked out?",
        "Hi, one of our buyers asked why Syncora always suggests oil filters for Jaipur in multiples "
        "of 12, even when they only need a few. Could you explain how the quantity is calculated?\n\nThanks, Priya",
        priority="P3", at=_at("2026-11-03 10:15"))
    tickets.triage(t1, "P4", "Inventory", "How-to question, no business impact.", at=_at("2026-11-03 11:02"))
    tickets.change_status(t1, "Investigating", at=_at("2026-11-03 11:05"),
                          reply_text="Hi Priya, thanks for the question - I'll come back with a breakdown today.")
    tickets.change_status(
        t1, "Resolved", at=_at("2026-11-03 16:40"), root_cause_type="QUESTION",
        reply_text="Suggested order = demand over lead time + review week + safety stock - on hand - on order, "
                   "then rounded UP to the pack size. The oil filter comes in boxes of 12, so the order is always "
                   "a multiple of 12. Worked example in KB-0001 'How the suggested order quantity is calculated'.",
        resolution_note="Explained the formula and pack-size rounding; shared KB-0001.")
    tickets.customer_reply(t1, "Clear now, thank you!", at=_at("2026-11-04 09:20"))
    tickets.change_status(t1, "Closed", at=_at("2026-11-04 09:25"))

    # 2) Machine down at a dealer, raised in the evening. First reply next morning -> response SLA MISSED.
    t2 = tickets.create_ticket(
        "Anand Krishnan (Service Manager, Coromandel Equipment Co - Chennai dealer)",
        "Machine down - need a hydraulic pump urgently",
        "We have a backhoe down at a quarry site and no hydraulic gear pump in stock. The customer is losing "
        "money every hour. Is there any way to find one quickly?",
        priority="P2", at=_at("2026-11-12 18:30"))
    tickets.triage(t2, "P2", "Retail", "Customer machine down, single dealer.", at=_at("2026-11-13 09:05"))
    tickets.change_status(t2, "Investigating", at=_at("2026-11-13 09:10"),
                          reply_text="Hi Anand, sorry for the slow reply. Checking stock across the network now.")
    tickets.add_note(t2, "Nearby-stock lookup: DLR-BLR has 3 pumps and no pump sales since June.",
                     at=_at("2026-11-13 09:25"))
    tickets.change_status(
        t2, "Resolved", at=_at("2026-11-13 09:40"), root_cause_type="QUESTION",
        reply_text="Garden City Infra Equipment (Bengaluru) has 3 hydraulic pumps and no recent demand for them. "
                   "Please raise a dealer-to-dealer transfer. You can check this yourself any time with the "
                   "nearby-stock lookup in the Retail view.",
        resolution_note="Pointed the dealer to spare stock at DLR-BLR via the nearby-stock lookup.")
    tickets.customer_reply(t2, "Got the pump from Bengaluru, machine is running again. Thanks!",
                           at=_at("2026-11-14 17:05"))
    tickets.change_status(t2, "Closed", at=_at("2026-11-14 17:10"))

    # 3) Enhancement request, now waiting on the customer -> resolution clock PAUSED.
    t3 = tickets.create_ticket(
        PRICING, "Can the ERP price file include the competitor price?",
        "Our sales team would like to see the competitor price next to our retail price in the ERP. "
        "Can the price export include it?\n\nMeera",
        priority="P3", at=_at("2026-11-25 11:00"))
    tickets.triage(t3, "P4", "Price", "Enhancement request, no impact on current operations.",
                   at=_at("2026-11-25 11:30"))
    tickets.change_status(t3, "Investigating", at=_at("2026-11-25 11:35"),
                          reply_text="Hi Meera, thanks - checking what the ERP interface allows.")
    tickets.change_status(
        t3, "Waiting on customer", at=_at("2026-11-25 15:20"),
        reply_text="The ERP interface spec fixes the price file to 6 columns today. Could you check with your "
                   "ERP team whether they can accept an extra column, and which competitor price you want shown?")
    return [t1, t2, t3]
