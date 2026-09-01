from fastapi import FastAPI, Header, HTTPException, Depends
from pydantic import BaseModel
from typing import Optional
import os
from aeve_anchor.edit_applier import apply_edit
from aeve_anchor.symbol_table import SymbolTable

app = FastAPI()

async def verify_token(x_aeve_token: str = Header(None)):
    expected_token = os.environ.get("AEVE_API_TOKEN")
    if not expected_token:
        raise HTTPException(status_code=503, detail="Legacy anchor server is disabled without AEVE_API_TOKEN")
    if x_aeve_token != expected_token:
        raise HTTPException(status_code=401, detail="Invalid API Token")

class EditRequest(BaseModel):
    file_path: str
    language: str
    marker_id: str
    new_code: str
    last_known_content: str
    confirm_fuzzy: Optional[bool] = False

@app.post("/edit_symbol", dependencies=[Depends(verify_token)])
def edit_symbol_endpoint(req: EditRequest):
    root = os.path.realpath(os.environ.get("AEVE_ROOT") or os.getcwd())
    path = os.path.realpath(req.file_path)
    if os.path.commonpath([root, path]) != root:
        raise HTTPException(status_code=403, detail="file path is outside AEVE_ROOT")
    def confirm_callback(fuzzy_res):
        return bool(req.confirm_fuzzy)
        
    res = apply_edit(
        path,
        req.language,
        req.marker_id,
        req.new_code,
        req.last_known_content,
        confirm_callback
    )
    
    if res.status == "applied":
        return {"status": "success", "message": "Edit applied successfully."}
        
    if res.status == "failed":
        if res.reason == "needs_confirmation" and res.details:
            match = res.details[0]
            msg = (f"Match ambiguous for marker '{req.marker_id}'. "
                   f"Did you mean '{match.qualified_name}' at line {match.unit_start_line}? "
                   "If yes, call this tool again with confirm_fuzzy=true.")
            return {"status": "needs_confirmation", "message": msg}
            
        return {"status": "failed", "reason": res.reason}

class ReadRequest(BaseModel):
    file_path: str
    language: str
    marker_ids: list[str]

@app.post("/read_symbol", dependencies=[Depends(verify_token)])
def read_symbol_endpoint(req: ReadRequest):
    try:
        root = os.path.realpath(os.environ.get("AEVE_ROOT") or os.getcwd())
        path = os.path.realpath(req.file_path)
        if os.path.commonpath([root, path]) != root:
            raise HTTPException(status_code=403, detail="file path is outside AEVE_ROOT")
        with open(path, "r", encoding="utf-8") as f:
            source = f.read()
            
        table = SymbolTable(source, req.language)
        results = {}
        for m_id in req.marker_ids:
            unit = table.get(m_id)
            if unit:
                # Reconstruct with the marker comment for clarity
                from aeve_anchor.markers import _comment_prefix
                comment_prefix = _comment_prefix(req.language)
                results[m_id] = f"{comment_prefix} @aeve:{m_id}\n{unit.content_snapshot}"
            else:
                results[m_id] = f"Error: Marker {m_id} not found in {req.file_path}."
                
        return {"status": "success", "data": results}
    except HTTPException:
        raise
    except Exception as e:
        return {"status": "error", "message": str(e)}
