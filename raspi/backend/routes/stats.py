"""
routes/stats.py — Endpoint data statistik dan analytics.

Setiap route handler di sini sengaja dibuat tipis:
hanya terima request, panggil service, return hasil.
Tidak ada logic di sini.
"""

from fastapi import APIRouter
from backend.services import gate_service
from backend.services.redis_service import r
from backend.services.websocket_manager import manager
import json

router = APIRouter(prefix="/api", tags=["stats"])


@router.get("/stats")
def api_stats():
    return gate_service.get_stats()


@router.get("/analytics")
def api_analytics():
    return gate_service.get_analytics()


@router.get("/loadbalance")
def api_loadbalance():
    return gate_service.get_load_balance()


@router.get("/network")
def api_network():
    return gate_service.get_network()


@router.get("/deny-reasons")
def api_deny_reasons():
    return gate_service.get_deny_reasons()


@router.get("/quota")
def api_quota():
    return gate_service.get_quota()


@router.get("/log")
def api_log(limit: int = 100):
    """Log keputusan tap (gate:log) dengan ts_ms kanonik."""
    return gate_service.get_log_entries(limit)


@router.get("/trace")
def api_trace(limit: int = 200):
    """Log alur receiver/transmit (RX, DECISION, TX, GATEWAY, SERIAL)."""
    return gate_service.get_trace(limit)
