"""Mock room service: a fake meeting link per attempt."""


class MockRooms:
    def create_link(self, interview_id: str, attempt: int) -> str:
        return f"mock://interview/{interview_id}/{attempt}"
