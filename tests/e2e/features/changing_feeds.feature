Feature: Changing feeds
  A reader adds and removes feeds in Settings, and the next issue is made from the ones they have.

  Scenario: The next issue is made from the feeds the reader kept
    Given a reader with an issue
    When they add two more feeds with new articles
    And an hour passes before their issue is due
    And they remove one of the two
    And their next issue is made
    Then it shows the articles of the feed they kept
    And it shows none of the feed they removed
