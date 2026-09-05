import os
import re
import base64
import mimetypes
from memory.logger import get_logger

logger = get_logger(__name__)

# Pattern to match `@path` attachments injected by the UI
# Example: @.aeve/uploads/screenshot.png
ATTACHMENT_PATTERN = re.compile(r"^@(.+)$", re.MULTILINE)

def _is_image(path: str) -> bool:
    mime, _ = mimetypes.guess_type(path)
    return mime is not None and mime.startswith("image/")

def inject_vision(content: str, workspace_root: str) -> list:
    """
    Scans the message content for @path references.
    If the path points to an image file, it converts the message into a Litellm
    multi-modal array payload, embedding the image as a base64 data URI.
    
    If no images are found, it returns the original string to avoid breaking
    models that do not support multi-modal inputs.
    """
    if not content or not isinstance(content, str):
        return content
        
    found_images = []
    
    # Extract all @path lines
    for match in ATTACHMENT_PATTERN.finditer(content):
        rel_path = match.group(1).strip()
        full_path = os.path.join(workspace_root, rel_path)
        
        if os.path.isfile(full_path) and _is_image(full_path):
            found_images.append((match.group(0), full_path))
            
    if not found_images:
        return content
        
    logger.info(f"Vision integration: Detected {len(found_images)} image attachment(s). Injecting base64 data.")
    
    # We found images. We need to strip the @path references from the text
    # so the LLM doesn't just see the raw file path, and then build the payload.
    clean_text = content
    for raw_ref, _ in found_images:
        clean_text = clean_text.replace(raw_ref, "").strip()
        
    payload = [{"type": "text", "text": clean_text}]
    
    for _, full_path in found_images:
        try:
            mime, _ = mimetypes.guess_type(full_path)
            if not mime:
                mime = "image/jpeg"
                
            with open(full_path, "rb") as f:
                img_data = f.read()
                
            # Resize or compress here if needed, but we assume UI handles size limits
            b64_str = base64.b64encode(img_data).decode("utf-8")
            
            payload.append({
                "type": "image_url",
                "image_url": {
                    "url": f"data:{mime};base64,{b64_str}"
                }
            })
        except Exception as e:
            logger.warning(f"Failed to read image for vision injection: {full_path} - {e}")
            
    return payload if len(payload) > 1 else content
