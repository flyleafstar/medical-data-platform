package com.lingshu.medgov.pilot;

public class PilotException extends RuntimeException {
  public final int status;

  public PilotException(int status, String message) {
    super(message);
    this.status = status;
  }

  public static PilotException bad(String message) {
    return new PilotException(400, message);
  }

  public static PilotException forbidden(String message) {
    return new PilotException(403, message);
  }

  public static PilotException conflict(String message) {
    return new PilotException(409, message);
  }
}
