; sd2link.inc -- sd2snes+ Link SDK v1: constants (ca65)
; SPDX-License-Identifier: MIT
; Copyright (c) 2026 Luan Freitas (@ludufre). See SPEC.md for the meaning of every value.

.ifndef SD2LINK_INC
SD2LINK_INC = 1

LK_LIB_MAJOR        = 1
LK_LIB_MINOR        = 2

; ---- identification block (IDREG v3), banks $00-$3F/$80-$BF
LK_IDREG            = $002BC0
LK_IDREG_MAGIC      = $53
LK_IDREG_CAP_SDK    = $10

; IDREG +5: SDK status
LK_SDK_NONE         = 0
LK_SDK_OPEN         = 1
LK_SDK_DECLINED     = 2
LK_SDK_NO_MAP       = 3
LK_SDK_DENIED       = 4
LK_SDK_NO_ASK       = 5
LK_SDK_BUSY         = 6
LK_SDK_NOT_SD2SNES  = $FF       ; library only: no identification block at all

; ---- mailbox header offsets (from the mailbox base)
LKMB_MAGIC          = $00
LKMB_VERSION        = $04
LKMB_FWFLAGS        = $05
LKMB_NSLOTS         = $06
LKMB_SLOTPAGES      = $07
LKMB_REQOFF         = $08
LKMB_RSPOFF         = $0A
LKMB_BULKOFF        = $0C
LKMB_BULKSIZE       = $0E
LKMB_APPID          = $10
LKMB_REQ_HEAD       = $20       ; game
LKMB_RSP_TAIL       = $21       ; game
LKMB_GAME_EPOCH     = $22       ; game
LKMB_REQ_TAIL       = $40       ; host
LKMB_RSP_HEAD       = $41       ; host
LKMB_HOST_EPOCH     = $42       ; host
LKMB_STATE          = $43       ; host
LKMB_HEARTBEAT      = $44       ; host
LKMB_HFLAGS         = $45       ; host
LKMB_SERVICES       = $46       ; host
LKMB_PROTO          = $48       ; host
LKMB_MAXFLIGHT      = $49       ; host
LKMB_MAXPAYLOAD     = $4A       ; host
LKMB_HOSTVER        = $50       ; host, 16 bytes

; ---- slot
LKS_OP              = 0
LKS_TAG             = 1
LKS_EPOCH           = 2
LKS_STATUS          = 3
LKS_LEN             = 4
LKS_PAYLOAD         = 8
LK_MAX_PAYLOAD      = 248

; ---- host states
LK_ST_ABSENT        = 0
LK_ST_READY         = 1
LK_ST_POLICY_OFF    = 2
LK_ST_BUSY          = 3
LK_ST_USER_OFF      = 4

; ---- host flags
LK_HF_ONLINE        = $01
LK_HF_PAIRED        = $02
LK_HF_REGISTERED    = $04
LK_HF_DEVMODE       = $08
LK_HF_RA            = $10

; ---- services
LK_SV_CORE          = $0001
LK_SV_LED           = $0002
LK_SV_IDENTITY      = $0004
LK_SV_KV            = $0008
LK_SV_SCORE         = $0010
LK_SV_HTTP          = $0020
LK_SV_PRESENCE      = $0040
LK_SV_ROOMS         = $0080
LK_SV_KEYB          = $0100
LK_SV_MSG           = $0200
LK_SV_SOCKET        = $0400

; ---- ops (a response is op | $80)
LK_OP_HELLO         = $01
LK_OP_STATUS        = $02
LK_OP_TIME          = $03
LK_OP_LED           = $04
LK_OP_IDENTITY      = $05
LK_OP_KV_GET        = $10
LK_OP_KV_PUT        = $11
LK_OP_KV_DEL        = $12
LK_OP_SCORE_POST    = $18
LK_OP_SCORE_TOP     = $19
LK_OP_SCORE_ME      = $1A
LK_OP_FETCH_OPEN    = $20
LK_OP_FETCH_READ    = $21
LK_OP_FETCH_CLOSE   = $22
LK_OP_FILE_FETCH    = $24
LK_OP_FILE_LIST     = $25
LK_OP_FILE_READ     = $26
LK_OP_FILE_DELETE   = $27
LK_OP_FILE_SPACE    = $29
LK_OP_PRESENCE      = $28
LK_OP_ROOM_CREATE   = $30
LK_OP_ROOM_JOIN     = $31
LK_OP_ROOM_LEAVE    = $32
LK_OP_PEER_SEND     = $33
LK_OP_SOCK_OPEN     = $34
LK_OP_SOCK_SEND     = $35
LK_OP_SOCK_RECV     = $36
LK_OP_SOCK_CLOSE    = $37
LK_RSP              = $80
LK_EV_HOST_STATE    = $C0
LK_EV_ROOM_STATE    = $C1
LK_EV_PEER_DATA     = $C2
LK_EV_PEER_DROPS    = $C3
LK_EV_FILE_PROGRESS = $C4

; ---- status codes
LK_OK               = $00
LK_E_UNSUPPORTED    = $01
LK_E_BADREQ         = $02
LK_E_DENIED         = $03
LK_E_OFFLINE        = $04
LK_E_BUSY           = $05
LK_E_RATE           = $06
LK_E_QUOTA          = $07
LK_E_NOTFOUND       = $08
LK_E_TOOBIG         = $09
LK_E_TIMEOUT        = $0A
LK_E_REMOTE         = $0B
LK_E_DOMAIN         = $0C
LK_E_CONFLICT       = $0D
LK_E_RANGE          = $0E
LK_E_INTERNAL       = $0F

; ---- FETCH (SPEC 8.8)
LK_FM_GET           = 0         ; method
LK_FM_POST          = 1
LK_FO_RESUME        = $01       ; open flags
LK_FO_COND          = $02
LK_FR_NOT_MODIFIED  = $01       ; open answer flags
LK_FR_PROXY         = $02
LK_FR_RANGES        = $04
LK_FR_PARTIAL       = $08
LK_FR_NO_LENGTH     = $10
LK_FD_EOF           = $01       ; read answer flags
LK_FETCH_READ_MAX   = 32768     ; one read at most (the game names a range of the bulk area)
LK_FETCH_DEPTH      = 4         ; reads of one stream in flight at once, answered in order

LK_SOCK_MSG_MAX     = 4096
LK_SOCK_DEPTH       = 4
LK_REMOTE_HTTP      = 6
LK_SKO_LATEST       = $01
LK_SKS_TEXT         = $01
LK_SKS_BULK         = $02
LK_SKR_TEXT         = $01
LK_SKR_CUT          = $02
LK_SKR_CLOSED       = $80
LK_SKW_GAME         = 0
LK_SKW_SERVER       = 1
LK_SKW_LOST         = 2
LK_SKW_PROTOCOL     = 3
LK_SKW_WITHDRAWN    = 4

; ---- FILES (SPEC 8.12): the game's own folder on the card
LK_FILE_NAME_MAX    = 32        ; 1-32 of [A-Za-z0-9._-], not starting with '.'
LK_FILE_READ_MAX    = 32768

; ---- tags
LK_TAG_NONE         = $00       ; fire-and-forget
LK_TAG_HELLO        = $FE       ; the library's own HELLO

; ---- liveness: frames without a heartbeat before the host counts as stale (3 s at 60 Hz)
LK_STALE_FRAMES     = 180

; ---- the mailbox base: bank $EF on the cartridge; a WRAM stand-in in emulator mode (SPEC 14)
.ifndef LK_EMU
LK_EMU = 0
.endif
.if LK_EMU
LK_MB               = $7F0000
.else
LK_MB               = $EF0000
.endif
LK_BULK             = LK_MB + $4000   ; the bulk area (48 KB on the cartridge, 16 KB in emulator mode)

.endif
