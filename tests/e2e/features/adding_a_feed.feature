Feature: Adding a feed
  A reader who adds a page that has no feed is told so, and nothing is saved.

  Scenario: A page with no feed is refused and not saved
    Given a reader with no sources
    When they add the address of a page that links no feed
    Then they are told there is no feed there
    And they still have no sources
