# Moon Breakers — Ghidra Function Labels

Applied 2026-05-18. All labels apply to `mb.exe` in the `Moonbreakers` Ghidra project.

## Function Renames

| Address | Label | Confidence | Notes |
|---------|-------|------------|-------|
| `0x4f8ba0` | `HttpJsonRequest_OnSuccess` | High | Secondary vtable[0] of HttpUberNetJsonRequest; called when HTTP 2xx received; parses response JSON and dispatches callback |
| `0x4f8990` | `HttpJsonRequest_OnFailure` | High | Secondary vtable[1]; called on HTTP failure; logs "<< FAILED" |
| `0x4f8a60` | `HttpJsonRequest_OnAborted` | High | Secondary vtable[2]; called on abort; logs "<< ABORTED" |
| `0x4f8650` | `HttpStatus_ToResultCode` | High | vtable[3] of primary HttpUberNetJsonRequest vtable; maps HTTP status to internal result code (200-299→0, 401→2, 404→3, 503→4, else→5) |
| `0x4f6120` | `Callback1_Dispatch` | High | `zu::Callback1MemberFuncHelper::operator()`; sets ECX=service ptr from callback+0x8, jumps to function ptr at callback+0xc |
| `0x4f2930` | `UserInfoCallback` | High | **Symbol only** (Ghidra did not auto-define function boundary). Handles UserInfo GET response; clears service+0x3c; calls `UserInfo_ParseJson`; SEH handler at 0x4f2b5e broadcasts status=2 on any exception |
| `0x4e7ef0` | `UserInfo_ParseJson` | High | Parses UserInfo JSON; reads UberName/DisplayName at root; navigates VirtualCurrency; calls `JsonValue_NavigateField` on service+0x48 — throws if not type=5 object |
| `0x500a60` | `JsonValue_NavigateField` | High | JSON field navigator; throws `std::runtime_error("Json value isn't an object")` if current node type != 5 |
| `0x4eda70` | `UberNet_HandleError` | High | Maps internal result codes to status broadcasts; result=3/4/5 → `UberNet_BroadcastStatus(2)` = "Connection failed" |
| `0x4ed6f0` | `UberNet_BroadcastStatus` | High | Broadcasts connection status integer to all subscribers |
| `0x4f57d0` | `UberNetServiceImpl_Init` | High | vtable[4] of UberNetServiceImpl; creates UserInfo/Catalog/Inventory requests and PlayerProfileImpl; stores pending refs at service+0x3c/0xac/0x10c |
| `0x4f92f0` | `UserInfo_RequestFactory` | High | WindowsUberNetClientProvider vtable[1]; constructs HttpUberNetJsonRequest for UserInfo GET; stores &service+0x48 at request+0x18 |
| `0x4f88d0` | `HttpJsonRequest_Configure` | High | Initializes HttpUberNetJsonRequest fields: refcount=0, vtables, counter, URL ref, callback object |
| `0x44cb20` | `Authenticate_RequestFactory` | Medium | Referenced via "GC/Authenticate_v2" string at 0x5a58d0; constructs Authenticate POST request; stores result at service+0xb (sets byte to 1) |
| `0x502940` | `Json_Parse` | High | Top-level JSON parser; dispatches to string/array/object/number parsers by first character |
| `0x502640` | `Json_ParseObject` | High | Parses `{...}` JSON object; produces JsonValue with type=5; can throw on malformed input |

## Key Symbols (not function-defined in Ghidra)

| Address | Symbol | Notes |
|---------|--------|-------|
| `0x4f2930` | `UserInfoCallback` | Created as symbol label; disasm confirms standard PUSH EBP prologue |

## If a Label Needs Correcting

1. In Ghidra: right-click the function → Rename, or via CLI: `ghidra function rename OLD NEW --project Moonbreakers --program mb.exe`
2. Update this table with the corrected name and a note explaining what was wrong.

## Vtable Addresses (for reference)

| Address | Description |
|---------|-------------|
| `0x5ad6dc` | `HttpUberNetJsonRequest` primary vtable |
| `0x5ad6cc` | `HttpUberNetJsonRequest` secondary vtable (result handlers) |
| `0x5ad0c4` | `zu::Callback1MemberFuncHelper` vtable |
| `0x5a56bc` | `WindowsUberNetClientProvider` vtable |

## JsonValue Type Codes

| Code | Meaning |
|------|---------|
| 0 | null |
| 1 | bool |
| 2 | number |
| 3 | string |
| 4 | array |
| 5 | object ← required by `JsonValue_NavigateField` |
