package org.zar.jarlib.ffm;

/** Reports a failed archive operation or native FFM call. */
public final class ZarException extends Exception {
    /**
     * Creates an exception with a detail message.
     * @param message the detail message
     */
    public ZarException(String message) {
        super(message);
    }

    /**
     * Creates an exception with a detail message and cause.
     * @param message the detail message
     * @param cause the underlying cause
     */
    public ZarException(String message, Throwable cause) {
        super(message, cause);
    }
}
