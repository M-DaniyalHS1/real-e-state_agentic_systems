"""Social adapter: "publishes" listing posts in the sandbox.

What it does: publish_post writes a row in social_posts. Nothing goes on
Facebook or Zameen for real.

Checks: the platform is one the agency uses (settings.post_platforms), and
the listing still exists and is available. If P-002 sold while the post
waited for approval, the post is stopped here. (The orchestrator also runs
the Claim Checker again just before publishing, so a price that changed in
the meantime is caught too.)
"""
from typing import Any

from app.adapters import Env
from app.models import Property, SocialPost


def check_post(env: Env, p: dict[str, Any]) -> str | None:
    """Known platform, listing still on the market."""
    if p["platform"] not in env.settings.post_platforms:
        return f"unknown platform {p['platform']!r}; allowed: {', '.join(env.settings.post_platforms)}"
    prop = env.session.get(Property, str(p["property_id"]).upper())
    if prop is None:
        return f"listing {p['property_id']} does not exist"
    if prop.status != "available":
        return f"listing {prop.id} is {prop.status}; it cannot be advertised"
    return None


def publish(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Store the post as published."""
    post = SocialPost(property_id=str(p["property_id"]).upper(), platform=p["platform"], text=p["text"],
                      published_at=env.now)
    env.session.add(post)
    env.session.flush()
    return {"post_id": post.id, "platform": post.platform}


HANDLERS = {"publish_post": (check_post, publish)}
