"""Predefined fields for each project type. Edit this file to add your own types."""

# key: (label, question hint used if the AI is unavailable, required)
LIB = {
    "goal": ("Goal and success measure", "What should this project achieve, and how will you judge that it worked?", True),
    "audience": ("Target users", "Who will use it?", True),
    "pages": ("Pages and structure", "Which pages do you need, and about how many?", True),
    "screens": ("Screens", "Which screens or sections must the app have?", True),
    "features": ("Features (must-have)", "Which features are required for launch (forms, login, payments, booking, editing)?", True),
    "out_of_scope": ("Out of scope", "Is there anything that is clearly NOT included?", False),
    "content_owner": ("Content provided by", "Who supplies the text, images and logo, and by when?", True),
    "design_refs": ("Design references", "Which example sites or apps do you like, and what do you like about them?", False),
    "platform": ("Platform / tech", "Is there a required platform or technology (for example WordPress, Shopify, custom code)?", True),
    "platforms": ("Target devices", "Which devices must it run on (Android, iOS, both)?", True),
    "integrations": ("Integrations", "Which outside tools must it connect to (payments, email, maps, CRM)?", False),
    "backend": ("Backend / data", "Where will the data live, and do you already have a backend?", False),
    "hosting": ("Domain and hosting", "Who owns and pays for the domain and hosting, and who deploys it?", True),
    "products": ("Products and catalogue", "How many products are there, and who adds them?", True),
    "payments": ("Payments", "Which payment methods and currencies do you need?", True),
    "shipping": ("Shipping and delivery", "How are orders delivered, and to which regions?", False),
    "deadline": ("Deadline", "What is the exact delivery date, and is anything tied to it (launch, event)?", True),
    "budget": ("Budget and payment terms", "What is the budget, and is pricing fixed or hourly?", True),
    "revisions": ("Revision rounds", "How many rounds of revisions are included?", True),
    "definition_of_done": ("Definition of done", "What must be true for you to accept the project as finished?", True),
    "decision_maker": ("Decision-maker", "Who gives the final approval on your side?", True),
    "support_after": ("Support after launch", "Do you need support or maintenance after launch, and for how long?", False),
}

TYPES = {
    "website": {
        "label": "Website",
        "fields": ["goal", "audience", "pages", "features", "out_of_scope", "content_owner", "design_refs",
                   "platform", "hosting", "deadline", "budget", "revisions", "definition_of_done",
                   "decision_maker", "support_after"],
    },
    "mobile_app": {
        "label": "Mobile app",
        "fields": ["goal", "audience", "platforms", "screens", "features", "integrations", "backend",
                   "content_owner", "design_refs", "deadline", "budget", "revisions", "definition_of_done",
                   "decision_maker", "support_after"],
    },
    "online_store": {
        "label": "Online store",
        "fields": ["goal", "audience", "products", "pages", "payments", "shipping", "features", "content_owner",
                   "platform", "hosting", "deadline", "budget", "revisions", "definition_of_done", "decision_maker"],
    },
}
