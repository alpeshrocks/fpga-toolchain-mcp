module shift_register (
    input  wire       clk,
    input  wire       rst,
    input  wire       load,
    input  wire       shift,
    input  wire [7:0] din,
    input  wire       serial_in,
    output reg  [7:0] q,
    output wire       serial_out
);
    assign serial_out = q[7];

    always @(posedge clk) begin
        if (rst)
            q <= 8'd0;
        else if (load)
            q <= din;
        else if (shift)
            q <= {q[6:0], serial_in};
    end
endmodule
