"""DOJI engine: blackboard controller, model adapters and the local server.

Layers (system design section 9):
  events      append-only run log (the blackboard) and the state reducer
  adapters    model workers: text in, text out, no tools
  trust       stance parser, fact binding, structured chief output checks
  connectors  data tools that fill the evidence ledger before any model call
  controller  the scheduler: fixed steps, caps, pause/resume, interjections
  server      127.0.0.1 HTTP surface for Roundtable and Desk
"""
