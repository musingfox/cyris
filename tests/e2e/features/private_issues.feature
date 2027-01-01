Feature: Private issues
  A reader's issues are theirs alone.

  Scenario: A reader cannot open another reader's issue
    Given two readers who each have an issue
    When one opens the address of the other's issue
    Then they see nothing of the other's issue
