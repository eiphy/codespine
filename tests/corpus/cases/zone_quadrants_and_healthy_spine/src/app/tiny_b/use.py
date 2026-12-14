from app.tiny_a.tags import MinorTag


def format_tag(tag: MinorTag) -> str:
    return f"{tag.tag_key}={tag.tag_value}"
