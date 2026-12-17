module serial_tx (
    input  wire       clk,
    input  wire       rst,
    input  wire       start,
    input  wire [7:0] data,
    output reg        tx,
    output wire       busy
);
    // One clock per bit: start bit, eight data bits least significant first, stop bit.
    reg [3:0] position;
    reg [7:0] shifter;

    assign busy = (position != 4'd0);

    always @(posedge clk) begin
        if (rst) begin
            tx       <= 1'b1;
            position <= 4'd0;
            shifter  <= 8'd0;
        end else if (position == 4'd0) begin
            tx <= 1'b1;
            if (start) begin
                tx       <= 1'b0;
                shifter  <= data;
                position <= 4'd1;
            end
        end else if (position <= 4'd8) begin
            tx       <= shifter[7];
            shifter  <= {shifter[6:0], 1'b0};
            position <= position + 4'd1;
        end else begin
            tx       <= 1'b1;
            position <= 4'd0;
        end
    end
endmodule
