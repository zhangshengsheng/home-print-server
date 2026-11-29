#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一错误码体系（V1.2 F-34）。"""


class ApiError(Exception):
    def __init__(self, http_status: int, code: str, message: str, details=None):
        super().__init__(message)
        self.http_status = http_status
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self, request_id: str = "") -> dict:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
                "request_id": request_id,
            }
        }


def invalid_parameter(message: str, details=None):
    return ApiError(400, "invalid_parameter", message, details)


def conflicting_options(message: str, details=None):
    return ApiError(400, "conflicting_options", message, details)


def unauthorized(message: str = "API Key 缺失或错误"):
    return ApiError(401, "unauthorized", message)


def forbidden(message: str = "来源 IP 或权限不允许"):
    return ApiError(403, "forbidden", message)


def job_not_found(job_id: str = ""):
    return ApiError(404, "job_not_found", "任务或文件不存在", {"job_id": job_id})


def invalid_job_state(message: str, details=None):
    return ApiError(409, "invalid_job_state", message, details)


def idempotency_conflict(message: str, details=None):
    return ApiError(409, "idempotency_conflict", message, details)


def payload_too_large(message: str, details=None):
    return ApiError(413, "payload_too_large", message, details)


def unsupported_format(message: str, details=None):
    return ApiError(415, "unsupported_format", message, details)


def unsupported_option(message: str, details=None):
    return ApiError(422, "unsupported_option", message, details)


def rate_limited(message: str = "请求过于频繁", details=None):
    return ApiError(429, "rate_limited", message, details)


def internal_error(message: str = "服务端内部错误", details=None):
    return ApiError(500, "internal_error", message, details)


def printer_unavailable(message: str = "打印机离线或不可用", details=None):
    return ApiError(503, "printer_unavailable", message, details)


def queue_full(message: str = "任务队列已满", details=None):
    return ApiError(503, "queue_full", message, details)


def storage_unavailable(message: str = "存储空间不足或目录不可写", details=None):
    return ApiError(503, "storage_unavailable", message, details)


def backend_timeout(message: str = "打印/扫描后端超时", details=None):
    return ApiError(504, "backend_timeout", message, details)
