Feature: Daily issue
  A reader's issue comes out at the hour they chose, without their asking for it.

  Scenario: The issue is in the archive soon after the reader's hour
    Given a reader whose issues come out at this hour
    And a feed with new articles among their sources
    When the hour comes
    Then within <on-time limit> the archive lists today's issue
    And it shows the feed's new articles
