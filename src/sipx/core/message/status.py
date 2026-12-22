"""SIP status codes, reason phrases and methods, in the style of :mod:`http`.

Values come from the IANA "Session Initiation Protocol (SIP) Parameters"
registry. Status codes from the following RFCs are all observed:

 * RFC 3261: SIP: Session Initiation Protocol
 * RFC 3262: Reliability of Provisional Responses (PRACK)
 * RFC 3265, RFC 6665: SIP-Specific Event Notification
 * RFC 3329: Security Mechanism Agreement for SIP
 * RFC 3903: SIP Extension for Event State Publication
 * RFC 4028: Session Timers in SIP
 * RFC 4412: Communications Resource Priority for SIP
 * RFC 4474, RFC 8224: Authenticated Identity Management in SIP
 * RFC 5079: Rejecting Anonymous Requests in SIP
 * RFC 5360: A Framework for Consent-Based Communications in SIP
 * RFC 5393: Addressing an Amplification Vulnerability in SIP Forking Proxies
 * RFC 5626: Managing Client-Initiated Connections in SIP (Outbound)
 * RFC 5839: An Extension to SIP Events for Conditional Event Notification
 * RFC 6086: SIP INFO Method and Package Framework
 * RFC 6228: Response Code for Indication of Terminated Dialog
 * RFC 6442: Location Conveyance for SIP
 * RFC 7647: Clarifications for the Use of REFER with RFC 6665
 * RFC 8197: A SIP Response Code for Unwanted Calls
 * RFC 8599: Push Notification with SIP
 * RFC 8688: A SIP Response Code for Rejected Calls
 * RFC 8876: Non-interactive Emergency Calls

Example::

    >>> SIPStatus.BUSY_HERE
    <SIPStatus.BUSY_HERE: 486>
    >>> SIPStatus(486).phrase
    'Busy Here'
    >>> SIPStatus.BUSY_HERE.is_client_error
    True
"""

from __future__ import annotations

from enum import IntEnum, StrEnum

__all__ = ["SIPMethod", "SIPStatus", "reason_phrase"]


class SIPStatus(IntEnum):
    """SIP status codes and reason phrases.

    Each member has three attributes: the integer ``value``, a short
    ``phrase`` (the reason phrase sent on the wire) and a longer
    ``description``. The ``is_*`` properties classify the code by class:
    1xx provisional, 2xx success, 3xx redirection, 4xx client error,
    5xx server error and 6xx global failure.
    """

    phrase: str
    description: str

    def __new__(cls, value: int, phrase: str, description: str = "") -> SIPStatus:
        member = int.__new__(cls, value)
        member._value_ = value
        member.phrase = phrase
        member.description = description
        return member

    @property
    def is_provisional(self) -> bool:
        """1xx: request received, processing continues."""
        return 100 <= self < 200

    @property
    def is_success(self) -> bool:
        """2xx: the action was received, understood and accepted."""
        return 200 <= self < 300

    @property
    def is_redirection(self) -> bool:
        """3xx: further action is needed to complete the request."""
        return 300 <= self < 400

    @property
    def is_client_error(self) -> bool:
        """4xx: the request has bad syntax or cannot be served by this server."""
        return 400 <= self < 500

    @property
    def is_server_error(self) -> bool:
        """5xx: the server failed to fulfil an apparently valid request."""
        return 500 <= self < 600

    @property
    def is_global_failure(self) -> bool:
        """6xx: the request cannot be fulfilled at any server."""
        return 600 <= self < 700

    # 1xx provisional
    TRYING = 100, "Trying", "Request received, the next hop is working on it"
    RINGING = 180, "Ringing", "The callee is being alerted"
    CALL_IS_BEING_FORWARDED = (
        181,
        "Call Is Being Forwarded",
        "The call is being forwarded to another destination",
    )
    QUEUED = 182, "Queued", "The callee is unavailable and the call is queued"
    SESSION_PROGRESS = (
        183,
        "Session Progress",
        "Progress information, often with early media",
    )
    EARLY_DIALOG_TERMINATED = (
        199,
        "Early Dialog Terminated",
        "An early dialog was terminated before the final response",
    )

    # 2xx success
    OK = 200, "OK", "The request succeeded"
    ACCEPTED = 202, "Accepted", "Accepted for processing; deprecated by RFC 6665"
    NO_NOTIFICATION = (
        204,
        "No Notification",
        "Subscription accepted but no NOTIFY will be sent for it",
    )

    # 3xx redirection
    MULTIPLE_CHOICES = (
        300,
        "Multiple Choices",
        "The address resolved to several choices, listed in Contact",
    )
    MOVED_PERMANENTLY = (
        301,
        "Moved Permanently",
        "The user is no longer at this address; see Contact",
    )
    MOVED_TEMPORARILY = (
        302,
        "Moved Temporarily",
        "Retry the request at the address in Contact",
    )
    USE_PROXY = 305, "Use Proxy", "The request must go through the proxy in Contact"
    ALTERNATIVE_SERVICE = (
        380,
        "Alternative Service",
        "The call failed, but alternative services are possible",
    )

    # 4xx client error
    BAD_REQUEST = 400, "Bad Request", "Malformed syntax"
    UNAUTHORIZED = 401, "Unauthorized", "User authentication is required"
    PAYMENT_REQUIRED = 402, "Payment Required", "Reserved for future use"
    FORBIDDEN = 403, "Forbidden", "Understood but refused; do not retry"
    NOT_FOUND = 404, "Not Found", "The user does not exist in this domain"
    METHOD_NOT_ALLOWED = (
        405,
        "Method Not Allowed",
        "The method is not allowed for this Request-URI; see Allow",
    )
    NOT_ACCEPTABLE = (
        406,
        "Not Acceptable",
        "No content acceptable per the request's Accept headers",
    )
    PROXY_AUTHENTICATION_REQUIRED = (
        407,
        "Proxy Authentication Required",
        "The client must authenticate with the proxy",
    )
    REQUEST_TIMEOUT = 408, "Request Timeout", "No final response in time"
    CONFLICT = 409, "Conflict", "Obsolete; listed for completeness"
    GONE = 410, "Gone", "The user existed once but is no longer available"
    LENGTH_REQUIRED = 411, "Length Required", "Obsolete; listed for completeness"
    CONDITIONAL_REQUEST_FAILED = (
        412,
        "Conditional Request Failed",
        "The precondition in a conditional PUBLISH was not met",
    )
    REQUEST_ENTITY_TOO_LARGE = (
        413,
        "Request Entity Too Large",
        "The request body is larger than the server accepts",
    )
    REQUEST_URI_TOO_LONG = (
        414,
        "Request-URI Too Long",
        "The Request-URI is longer than the server will interpret",
    )
    UNSUPPORTED_MEDIA_TYPE = (
        415,
        "Unsupported Media Type",
        "The body format is not supported; see Accept",
    )
    UNSUPPORTED_URI_SCHEME = (
        416,
        "Unsupported URI Scheme",
        "The Request-URI scheme is unknown to the server",
    )
    UNKNOWN_RESOURCE_PRIORITY = (
        417,
        "Unknown Resource-Priority",
        "No Resource-Priority value was understood",
    )
    BAD_EXTENSION = (
        420,
        "Bad Extension",
        "An extension in Proxy-Require or Require is not supported",
    )
    EXTENSION_REQUIRED = (
        421,
        "Extension Required",
        "The server needs an extension listed in Require",
    )
    SESSION_INTERVAL_TOO_SMALL = (
        422,
        "Session Interval Too Small",
        "Session-Expires is below the server's Min-SE",
    )
    INTERVAL_TOO_BRIEF = (
        423,
        "Interval Too Brief",
        "The requested expiration is too short; see Min-Expires",
    )
    BAD_LOCATION_INFORMATION = (
        424,
        "Bad Location Information",
        "The conveyed location information was malformed or unsatisfactory",
    )
    BAD_ALERT_MESSAGE = (
        425,
        "Bad Alert Message",
        "The alert message in a non-interactive emergency call was rejected",
    )
    USE_IDENTITY_HEADER = (
        428,
        "Use Identity Header",
        "The request must carry a valid Identity header",
    )
    PROVIDE_REFERRER_IDENTITY = (
        429,
        "Provide Referrer Identity",
        "REFER must include a valid Referred-By token",
    )
    FLOW_FAILED = (
        430,
        "Flow Failed",
        "The outbound flow to the user agent has failed",
    )
    ANONYMITY_DISALLOWED = (
        433,
        "Anonymity Disallowed",
        "Anonymous requests are rejected",
    )
    BAD_IDENTITY_INFO = 436, "Bad Identity Info", "Identity info is unusable"
    UNSUPPORTED_CERTIFICATE = (
        437,
        "Unsupported Certificate",
        "The identity certificate cannot be validated",
    )
    INVALID_IDENTITY_HEADER = (
        438,
        "Invalid Identity Header",
        "The Identity header signature is invalid",
    )
    FIRST_HOP_LACKS_OUTBOUND_SUPPORT = (
        439,
        "First Hop Lacks Outbound Support",
        "The edge proxy does not support SIP Outbound",
    )
    MAX_BREADTH_EXCEEDED = (
        440,
        "Max-Breadth Exceeded",
        "Forking was limited by Max-Breadth",
    )
    BAD_INFO_PACKAGE = (
        469,
        "Bad Info Package",
        "The INFO package is not supported in this dialog",
    )
    CONSENT_NEEDED = (
        470,
        "Consent Needed",
        "The recipient has not given consent to receive this request",
    )
    TEMPORARILY_UNAVAILABLE = (
        480,
        "Temporarily Unavailable",
        "The callee is currently unavailable",
    )
    CALL_TRANSACTION_DOES_NOT_EXIST = (
        481,
        "Call/Transaction Does Not Exist",
        "The request matches no existing dialog or transaction",
    )
    LOOP_DETECTED = 482, "Loop Detected", "The server detected a routing loop"
    TOO_MANY_HOPS = 483, "Too Many Hops", "Max-Forwards reached zero"
    ADDRESS_INCOMPLETE = (
        484,
        "Address Incomplete",
        "The Request-URI is incomplete, e.g. a partial number",
    )
    AMBIGUOUS = 485, "Ambiguous", "The Request-URI matches several users"
    BUSY_HERE = 486, "Busy Here", "The callee is busy at this endpoint"
    REQUEST_TERMINATED = (
        487,
        "Request Terminated",
        "The request was ended by BYE or CANCEL",
    )
    NOT_ACCEPTABLE_HERE = (
        488,
        "Not Acceptable Here",
        "The offered session description is not acceptable",
    )
    BAD_EVENT = 489, "Bad Event", "The event package is not understood"
    REQUEST_PENDING = (
        491,
        "Request Pending",
        "Another request is pending in this dialog",
    )
    UNDECIPHERABLE = (
        493,
        "Undecipherable",
        "An encrypted body could not be decrypted",
    )
    SECURITY_AGREEMENT_REQUIRED = (
        494,
        "Security Agreement Required",
        "A security mechanism must be agreed first",
    )

    # 5xx server error
    SERVER_INTERNAL_ERROR = (
        500,
        "Server Internal Error",
        "An unexpected condition prevented the server from fulfilling the request",
    )
    NOT_IMPLEMENTED = (
        501,
        "Not Implemented",
        "The server does not support the method",
    )
    BAD_GATEWAY = 502, "Bad Gateway", "Invalid response from a downstream server"
    SERVICE_UNAVAILABLE = (
        503,
        "Service Unavailable",
        "The server is overloaded or down for maintenance; see Retry-After",
    )
    SERVER_TIMEOUT = (
        504,
        "Server Time-out",
        "No timely response from a server needed to process the request",
    )
    VERSION_NOT_SUPPORTED = (
        505,
        "Version Not Supported",
        "The SIP protocol version is not supported",
    )
    MESSAGE_TOO_LARGE = (
        513,
        "Message Too Large",
        "The message is longer than the server can process",
    )
    PUSH_NOTIFICATION_SERVICE_NOT_SUPPORTED = (
        555,
        "Push Notification Service Not Supported",
        "The push notification service in the request is not supported",
    )
    PRECONDITION_FAILURE = (
        580,
        "Precondition Failure",
        "Session preconditions could not be met",
    )

    # 6xx global failure
    BUSY_EVERYWHERE = (
        600,
        "Busy Everywhere",
        "The callee is busy and no other endpoint will answer",
    )
    DECLINE = 603, "Decline", "The callee does not wish to participate"
    DOES_NOT_EXIST_ANYWHERE = (
        604,
        "Does Not Exist Anywhere",
        "The user does not exist anywhere",
    )
    NOT_ACCEPTABLE_ANYWHERE = (
        606,
        "Not Acceptable",
        "No endpoint accepts the offered session description",
    )
    UNWANTED = 607, "Unwanted", "The callee marked the call as unwanted"
    REJECTED = 608, "Rejected", "An intermediary rejected the call"


class SIPMethod(StrEnum):
    """SIP request methods and descriptions.

    Methods from the following RFCs are all observed:

     * RFC 3261: SIP: Session Initiation Protocol
     * RFC 3262: Reliability of Provisional Responses (PRACK)
     * RFC 3311: The SIP UPDATE Method
     * RFC 3428: SIP Extension for Instant Messaging (MESSAGE)
     * RFC 3515: The SIP Refer Method
     * RFC 3903: SIP Extension for Event State Publication
     * RFC 6086: SIP INFO Method and Package Framework
     * RFC 6665: SIP-Specific Event Notification

    Members compare equal to their string, so ``request.method == SIPMethod.INVITE``
    works with plain ``str`` methods.
    """

    description: str

    def __new__(cls, value: str, description: str) -> SIPMethod:
        member = str.__new__(cls, value)
        member._value_ = value
        member.description = description
        return member

    ACK = "ACK", "Confirm a final response to INVITE"
    BYE = "BYE", "Terminate a session"
    CANCEL = "CANCEL", "Cancel a pending request"
    INFO = "INFO", "Send application information within a dialog"
    INVITE = "INVITE", "Start a session or modify it (re-INVITE)"
    MESSAGE = "MESSAGE", "Send an instant message"
    NOTIFY = "NOTIFY", "Notify a subscriber of an event"
    OPTIONS = "OPTIONS", "Query capabilities"
    PRACK = "PRACK", "Acknowledge a reliable provisional response"
    PUBLISH = "PUBLISH", "Publish event state to a compositor"
    REFER = "REFER", "Ask the recipient to contact a third party"
    REGISTER = "REGISTER", "Bind an address-of-record to contact addresses"
    SUBSCRIBE = "SUBSCRIBE", "Request notification of an event"
    UPDATE = "UPDATE", "Modify session parameters without a re-INVITE"


def reason_phrase(status_code: int) -> str:
    """Return the registered reason phrase for ``status_code``, or ``""``."""
    try:
        return SIPStatus(status_code).phrase
    except ValueError:
        return ""
