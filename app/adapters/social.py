"""Social adapter: "publishes" listing posts in the sandbox.

What it does: publish_post writes a row in social_posts. Nothing goes on
Facebook or Zameen for real.

Checks: the platform is one the agency uses (settings.post_platforms), and
the listing still exists and is available. If P-002 sold while the post
waited for approval, the post is stopped here. (The orchestrator also runs
the Claim Checker again just before publishing, so a price that changed in
the meantime is caught too.)
"""
# "Any" means a value of any type; the action's details come as a dictionary.
from typing import Any

# Env is the "toolbox" each adapter gets: database, settings and the current time.
from app.adapters import Env
# Property = the listings table; SocialPost = the table of "published" posts.
from app.models import Property, SocialPost


# Before posting: can this post go out right now?
# "p" holds the action's details, e.g. {"platform": "facebook", "property_id": "P-002", "text": "..."}.
# Returns a reason why NOT (as text), or None when everything is fine.
def check_post(env: Env, p: dict[str, Any]) -> str | None:
    """Known platform, listing still on the market."""
    # Is the platform one the agency actually uses (listed in the settings)?
    if p["platform"] not in env.settings.post_platforms:
        # No: explain which platforms are allowed.
        return f"unknown platform {p['platform']!r}; allowed: {', '.join(env.settings.post_platforms)}"
    # Look up the listing in the database. ".upper()" turns "p-002" into "P-002".
    prop = env.session.get(Property, str(p["property_id"]).upper())
    # Nothing found: the listing id is wrong or was deleted.
    if prop is None:
        # Refuse, with the reason.
        return f"listing {p['property_id']} does not exist"
    # The listing exists, but is it still for sale or rent?
    if prop.status != "available":
        # It was sold or rented meanwhile, so advertising it would mislead people.
        return f"listing {prop.id} is {prop.status}; it cannot be advertised"
    # All checks passed: no reason to refuse.
    return None


# Actually "publish" the post (in the sandbox: save it in the database).
def publish(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Store the post as published."""
    # Build a new row for the social_posts table, stamped with the current time.
    post = SocialPost(property_id=str(p["property_id"]).upper(), platform=p["platform"], text=p["text"],
                      published_at=env.now)
    # Add the row to the database session (queued to be saved).
    env.session.add(post)
    # "flush" sends it to the database now, so the row gets its id number.
    env.session.flush()
    # Report back what happened: the new post's id and the platform.
    return {"post_id": post.id, "platform": post.platform}


# The table the adapter package reads: action name -> (check function, do-it function).
HANDLERS = {"publish_post": (check_post, publish)}
