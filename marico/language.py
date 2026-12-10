"""English prompts and text normalization for Marico calls."""
import re
import unicodedata

CALL_LANGUAGE = "en"

PHRASES = {
    "greeting": "Hello. Am I speaking with {retailer}?",
    "identity": "Could you confirm whether this is {retailer}?",
    "identity_yes_no": (
        "If this is {retailer}, please say yes. If I reached the wrong number, please let me know."
    ),
    "identity_unverified": "I couldn't verify the outlet. Thanks for your time.",
    "intro": "I'm calling from Marico to take an order. Are you available to place an order now?",
    "availability_question": "Can we discuss your order now, or would you prefer a callback?",
    "wrong": "Sorry for the inconvenience. Have a good day.",
    "dnc": (
        "Certainly, sir. I respect your preference. I'll update our records accordingly. Thank you for "
        "your time."
    ),
    "when": "Of course. What day and time would you like us to call back?",
    "callback": "Absolutely, we'll call you back {when}. Thank you.",
    "stocked": "Okay, you can place an order whenever you need stock. Have a good day.",
    "stop": "Okay. Thank you for your past cooperation. Have a good day.",
    "why": (
        "I understand. If you don't mind sharing, was there a reason you switched brands, such as price, "
        "availability, or discount?"
    ),
    "competitor_discount": "Would you mind telling me how much discount they offered?",
    "competitor_orders": "Thank you. If you don't mind, how many orders have you placed with them?",
    "catalog": "Do you need any other products from our catalog?",
    "competitor_done": "Absolutely, no problem.",
    "thanks": "Thank you for sharing.",
    "bye": "Okay, no problem. Have a great day.",
    "transfer": (
        "I understand. I'm transferring this call and the relevant details to a sales representative."
    ),
    "forward": (
        "I've forwarded your request to our sales representative. Would you like to continue with your "
        "order?"
    ),
    "late": (
        "I'm sorry your previous order was delayed. I've registered the complaint and will raise it with "
        "the distribution team."
    ),
    "damage": "I'm sorry to hear that. Could you confirm which products were damaged?",
    "issue_details": "Could you tell me what was wrong with the previous delivery?",
    "issue_saved": "I've registered your complaint for the distribution team.",
    "next": (
        "You last bought {qty} units of {product} {days} days ago in our records. Would you like to "
        "reorder it?"
    ),
    "next_out": (
        "Your previous purchase of {product} was {days} days ago in our records. It's currently out of "
        "stock. Would you like a follow-up for it?"
    ),
    "quantity": "How many units of {product} would you like?",
    "additional": "The current quantity of {product} is {qty}. How many additional units would you like?",
    "ambiguous": (
        "For {product}, do you mean {qty} units in total, or {qty} more units on top of the current "
        "{current}?"
    ),
    "boxes": "How many sellable units are in each box of {product}?",
    "bottles": "We record the order in {unit} units. How many individual units of {product} would you like?",
    "minimum": "The minimum for {product} is {qty} units. Would you like to proceed with {qty} units?",
    "pack": "Which product and pack would you like? The billing prices are {options}.",
    "product": "Which product and pack size would you like?",
    "unavailable": "I'm sorry, {product} is currently unavailable.",
    "alternatives": "Available sizes of the same product are {options}. Would you like one of those?",
    "restock": "We'll follow up once {product} is back in stock.",
    "limited": (
        "I'm sorry, we only have {available} units of {product}. Would you like those {available} units "
        "now and a follow-up for the remaining {remaining} when stock is replenished, or a different "
        "quantity?"
    ),
    "adjusted": "The draft order now has {qty} units of {product}.",
    "removed": "I've removed {product} from the draft.",
    "nothing": "Would you like to order anything else from the catalog?",
    "cross": "Our catalog also has {product}. Would you like to add it?",
    "readback": "Let me confirm your order.",
    "line": "{product}. {qty} units at {price} rupees each. Line total {total} rupees.",
    "grand": "Grand total {total} rupees. Shall I proceed with placing this order?",
    "discount": (
        "I understand. There are no additional discounts for this order at the moment. These are our "
        "current distribution billing prices. Would you like to proceed at the current prices?"
    ),
    "insist": (
        "I'm sorry, I'm not authorized to provide an additional discount. Would you like me to forward "
        "your request to a sales representative?"
    ),
    "cancel": (
        "I respect your decision. Would you like us to contact you when suitable offers or promotions are "
        "available?"
    ),
    "placed": (
        "Your order has been placed successfully. Thank you for choosing Marico. We look forward to "
        "serving you again. Have a great day."
    ),
    "repeat": "Could you say that again, please?",
    "changed_stock": (
        "Stock changed while we were talking. Let's review the affected quantities before placing the "
        "order."
    ),
    "clear_choice": "Please tell me which option you prefer.",
    "price": "The distributor billing prices are {options}.",
    "no_order": "There are no items in the draft order. Would you like to add something from the catalog?",
    "requirements": (
        "Are there any particular products running low in your store, or would you like suggestions based "
        "on your previous purchases?"
    ),
    "more_suggestions": "Would you like more suggestions, or shall we move on?",
    "recommend_quantity": (
        "You bought {last} units of {product} last time. The estimated quantity for this cycle is {qty} "
        "units after considering stock. Would you like {qty} units?"
    ),
    "recommend_average": "Your average monthly purchase was {qty} units.",
    "no_quantity_estimate": (
        "I don't have enough information to suggest a quantity for {product}. How many would you like?"
    ),
    "upsell": "Since you buy {usual}, would you be interested in the larger {product}?",
    "followup_quantity": "How many units of {product} would you need if it becomes available?",
    "followup_consent": (
        "May I record your requirement for {product} and contact you once availability is confirmed?"
    ),
    "unknown_stock": "I'm currently unable to verify the availability of {product}.",
    "available": "Current distributor availability is {options}.",
    "catalog_list": "Our catalog includes {options}. Which product would you like to discuss?",
    "mrp": "The reference MRP is {options}. Order totals use the distributor billing price.",
    "stock_draft": (
        "Your draft contains {current} units of {product}. There are {available} units in total, so I can "
        "add up to {extra} more."
    ),
    "stock_offer": (
        "I can supply {available} units of {product} now. Would you like {available} units or a different "
        "quantity?"
    ),
    "restock_check": (
        "You previously asked about {product} ({quantity}). Its current availability is {available} "
        "units. Do you still need it?"
    ),
    "bulk_options": "For {total}, the pack options are {options}. Which pack configuration would you like?",
    "bulk_unavailable": (
        "I can't match that total to whole packs of this product. Which pack and quantity would you "
        "prefer?"
    ),
    "quantity_confirm": "Shall I set {product} to {qty} units in the draft?",
    "invalid_quantity": "{product} is sold in whole units. Please give a valid whole quantity.",
    "fraction": "{product} is sold in whole units. Would you prefer {lower} or {upper} units?",
    "remove_confirm": "Do you want me to remove {product} from the draft?",
    "replace_confirm": "Would you like to replace {old} with {qty} units of {product}?",
    "replace_qty": "How many units of {product} would you like in place of {old}?",
    "each": "Could you confirm which products and pack sizes should get {qty} units each?",
    "complaint_question": "I'm sorry to hear that. Could you share {fields}?",
    "continue_after_issue": (
        "Would you like to continue discussing stock, or would you prefer our team to address the issue "
        "first?"
    ),
    "rep_unavailable": (
        "I'm sorry, sir. Our sales representatives are currently unavailable. May I arrange a callback at "
        "a convenient time?"
    ),
    "waiting_transfer": "A sales representative is available. Please hold while they join the call.",
    "hear": "Hello, are you able to hear me?",
    "silent_end": "It seems we may have a connection issue. Thank you for your time.",
    "unverified_details": (
        "I don't have verified information on that. I can connect you with a sales representative if you "
        "need help."
    ),
    "changed_price": "The distributor billing price changed. Please review the updated totals.",
    "unknown_replacement": "I couldn't identify the replacement pack. Which product and size would you like?",
    "replacement_changed": (
        "I can't supply the requested replacement quantity of {product}. The original item is still in "
        "your draft."
    ),
    "not_in_draft": "{product} isn't in your draft order.",
    "checkout_error": (
        "I haven't been able to confirm your order due to a technical issue. Would you like me to arrange "
        "a follow-up?"
    ),
}


def clean(value):
    value = unicodedata.normalize("NFKC", value).casefold().replace("’", "'")
    value = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in value)
    return re.sub(r"\s+", " ", value).strip()
