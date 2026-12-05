from .models import MemoryValidationError

class ConflictResolver:
    def __init__(self, repository): self.repository=repository

    def select(self,u,review_id,memory_id):
        review=self.repository.get_review(u,review_id)
        members={m['id']:m for m in review['memories']}
        if review['status']!='open' or review['stale'] or memory_id not in members:
            raise MemoryValidationError('衝突已失效，或所選記憶不屬於衝突。')
        return self.repository.commit_resolution(u,review,memory_id,{mid:'corrected' for mid in members if mid!=memory_id})
