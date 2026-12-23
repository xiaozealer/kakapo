"""Assistant entry point for the book and standalone chapter editor.

All server callables capture a saved scope. Only the global session owns URL
tokens and exposes the public fields. Nothing here creates a second project.
"""

import logging

from fastapi import HTTPException

from kakapo.runtime import protocol

from .assistant_book_edit import Bound, pace
from .book_scope import Clarify
from .narration import TakeChanged
from .take_repair import TakeRepairs

log = logging.getLogger(__name__)


class BookAssistant:
    def __init__(self, studio):
        self.studio = studio
        self.repairs = getattr(studio, "repairs", None) or TakeRepairs(studio.workflow, studio.url_of)

    def propose(self, context, request):
        """Run one book tool on its typed scope. A scope Studio cannot bind is refused with a reason."""
        if not context.get("book"):
            return None
        zh = context.get("lang") == "zh"
        links = []
        req = request
        try:
            bound = Bound(self.studio, req)
            if req.kind == "performance":
                from .assistant_book_performance import perform
                return perform(bound)
            if req.kind == "pace":
                return pace(bound)
            if req.kind in ("ambience", "quieter", "crowd-edit", "sound", "sound-edit"):
                from .assistant_book_sound import ambience
                return ambience(bound)
            from .assistant_book_listen import listen
            return listen(bound, self.repairs)
        except Clarify as exc:
            if not exc.setup:
                # A scope or value Studio cannot bind. The caller returns it to the model as a
                # refusal with Studio's sentence, so it can correct its arguments, or shows it on the form.
                raise
            from .conversation.context import link, say
            detail = str(exc)
            links.append(link(say(context), "models"))
        except TakeChanged:
            # The saved take no longer matches the voice clips, model or settings recorded with it.
            log.warning("Book tool %s found a take it cannot reuse", req.kind, exc_info=True)
            detail = ("这句已保存的录音与当时的声音片段、模型或设置不再一致，无法在其基础上修改。请先用当前声音重新生成这句。" if zh else
                      "This line's saved take no longer matches the voice clips, model or settings it was made with, so "
                      "Studio cannot build on it. Generate the line again with the current voices first.")
        except (HTTPException, KeyError, OSError, protocol.WorkerError, RuntimeError, ValueError):
            log.warning("Book tool %s could not run", req.kind, exc_info=True)
            detail = ("请检查已保存的章节和录音，重新打开后再试。" if zh else
                      "Check the saved chapter and its recordings, then reopen it and try again.")
        return dict(action="book-clarify", title="需要确认" if zh else "Check the selection", detail=detail, links=links)
