module sequence_detector (
    input  wire clk,
    input  wire rst,
    input  wire din,
    output wire detected
);
    // The last three bits seen; enough to recognise 1011 when the fourth arrives.
    reg [2:0] history;

    always @(posedge clk) begin
        if (rst)
            history <= 3'b000;
        else
            history <= {history[1:0], din};
    end

    assign detected = (history == 3'b101) && din;
endmodule
