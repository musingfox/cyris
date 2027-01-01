Feature: Voting on a story
  A reader votes on a story of an issue, and finds their vote there when they come back.

  Scenario: A vote stays on its story and leaves the issue as it was
    Given a reader with an issue
    When they vote a story down
    And they open the issue again
    Then it is as it was, with their vote on the story
    When they add another feed with new articles
    And their next issue is made
    Then the earlier issue still shows their vote
